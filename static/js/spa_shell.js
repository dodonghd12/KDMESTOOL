/**
 * SPA Shell Controller - Handles instant preloaded page navigation across all sidebar items
 */
(function () {
    const SPA_ROUTES = [
        { path: '/main', frameId: 'view-main', title: 'Main' },
        { path: '/scan-barcode-history', frameId: 'view-scan-barcode-history', title: 'Lịch sử quét tem theo Máy' },
        { path: '/print-barcode-history', frameId: 'view-print-barcode-history', title: 'Lịch sử in tem theo Máy' },
        { path: '/input-data-validation', frameId: 'view-input-data-validation', title: 'Kiểm tra cấp liệu' },
        { path: '/reprint', frameId: 'view-reprint', title: 'Truy vấn in bù' },
        { path: '/material-transfer', frameId: 'view-material-transfer', title: 'Tem vận chuyển' },
        { path: '/substitutions', frameId: 'view-substitutions', title: 'NVL thay thế' },
        { path: '/check-qc-data', frameId: 'view-check-qc-data', title: 'Check QC Data' },
        { path: '/check-mesync', frameId: 'view-check-mesync', title: 'Check Mesync' },
        { path: '/station-configuration', frameId: 'view-station-configuration', title: 'Thiết lập máy' },
        { path: '/technical-specifications', frameId: 'view-technical-specifications', title: 'Thông số kỹ thuật' },
        { path: '/gitlab-deleted-files', frameId: 'view-gitlab-deleted-files', title: 'Gitlab Deleted Files' },
        { path: '/postgres-deleted-data', frameId: 'view-postgres-deleted-data', title: 'Postgres Deleted Data' },
        { path: '/create-kd-account', frameId: 'view-create-kd-account', title: 'Tạo Tài Khoản' },
        { path: '/check-kd-account', frameId: 'view-check-kd-account', title: 'Kiểm Tra Tài Khoản' },
        { path: '/bypass', frameId: 'view-bypass', title: 'Bypass' },
        { path: '/printer-setup', frameId: 'view-printer-setup', title: 'Printer Setup' },
        { path: '/reprint-label-log', frameId: 'view-reprint-label-log', title: 'Reprint Label Log' },
        { path: '/site-reset-recovery', frameId: 'view-site-reset-recovery', title: 'Site Reset Recovery' }
    ];

    let currentRoutePath = null;
    window.__kd_all_pages_loaded = true;
    window.__kd_intro_finished = true;

    // Prefetch departments once at top shell level so all child iframes share the same single-flight request
    if (typeof window.getDepartments === 'function') {
        window.getDepartments();
    }

    function getNormalizedPath(pathname) {
        if (!pathname || pathname === '/') return '/main';
        return pathname.replace(/\/+$/, '');
    }

    function switchPage(targetPath, pushState = true) {
        const checkNorm = getNormalizedPath(targetPath);
        if (checkNorm === '/manual-data-insertion') {
            switchPage('/main', pushState);
            return;
        }
        const normPath = getNormalizedPath(targetPath);
        let route = SPA_ROUTES.find(r => r.path === normPath);

        if (!route) {
            const derivedFrameId = 'view-' + normPath.replace(/^\/+/, '');
            const existingFrame = document.getElementById(derivedFrameId);
            if (existingFrame) {
                route = { path: normPath, frameId: derivedFrameId, title: existingFrame.title || document.title || 'KDMES TOOL' };
            } else {
                route = SPA_ROUTES[0];
            }
        }

        if (currentRoutePath === route.path) return;
        currentRoutePath = route.path;

        // 1. Toggle iframe active class & ensure src is loaded
        const allFrames = document.querySelectorAll('.spa-view-frame');
        allFrames.forEach(frame => {
            if (frame.id === route.frameId) {
                // If this frame was lazy-deferred with data-src, load it immediately on demand
                if (frame.dataset.src && (!frame.src || frame.src.endsWith('about:blank') || frame.src === window.location.href)) {
                    frame.src = frame.dataset.src;
                    frame.removeAttribute('data-src');
                }
                frame.classList.add('active');
                try {
                    frame.contentWindow?.focus();
                } catch (e) { }
            } else {
                frame.classList.remove('active');
            }
        });

        // 2. Update sidebar active item & expand dropdown if needed
        updateSidebarMenu(route.path);

        // 3. Update document title & mobile header title
        if (route.title) {
            document.title = `${route.title}`;
            const mobileCurrentTitle = document.getElementById('mobileCurrentTitle');
            if (mobileCurrentTitle) {
                mobileCurrentTitle.textContent = route.title;
            }
        }

        // Auto close mobile drawer if open
        if (typeof window.closeMobileSidebar === 'function') {
            window.closeMobileSidebar();
        }

        // 4. Update browser URL without reload
        if (pushState && window.location.pathname !== route.path) {
            window.history.pushState({ path: route.path }, '', route.path);
        }
    }

    function updateSidebarMenu(activePath) {
        const sidebar = document.getElementById('sidebar');
        if (!sidebar) return;

        const links = sidebar.querySelectorAll('a[href]');
        let activeSubMenu = null;

        links.forEach(link => {
            const href = link.getAttribute('href');
            if (!href || href === '#' || href.startsWith('javascript:')) return;
            const linkPath = new URL(link.href, window.location.origin).pathname.replace(/\/+$/, '');
            const li = link.closest('li');
            if (!li) return;

            if (linkPath === activePath) {
                li.classList.add('active');
                const subMenu = li.closest('.sub-menu');
                if (subMenu) {
                    activeSubMenu = subMenu;
                    subMenu.classList.add('show');
                    const parentBtn = subMenu.previousElementSibling;
                    parentBtn?.classList.add('rotate');
                }
            } else {
                li.classList.remove('active');
            }
        });

        // Thu gọn tất cả các dropdown khác không chứa active item
        const allSubMenus = sidebar.querySelectorAll('.sub-menu');
        allSubMenus.forEach(subMenu => {
            if (subMenu !== activeSubMenu) {
                subMenu.classList.remove('show');
                const parentBtn = subMenu.previousElementSibling;
                parentBtn?.classList.remove('rotate');
            }
        });

        // Trigger smooth 280ms indicator slide
        if (typeof window.updateSidebarActiveIndicator === 'function') {
            window.updateSidebarActiveIndicator(true);
            setTimeout(() => window.updateSidebarActiveIndicator(true), 150);
            setTimeout(() => window.updateSidebarActiveIndicator(true), 320);
        } else {
            document.dispatchEvent(new CustomEvent('sidebar:update_indicator', { detail: { animate: true } }));
        }
    }

    function initFrameThemeSync() {
        const applyThemeAndReady = (frame) => {
            try {
                const doc = frame.contentDocument || frame.contentWindow?.document;
                if (!doc) return;
                const isLight = (localStorage.getItem('kd_theme') || 'dark') === 'light';
                doc.documentElement?.setAttribute('data-theme', isLight ? 'light' : 'dark');
                if (doc.body) {
                    doc.body.classList.toggle('theme-light', isLight);
                    doc.body.classList.remove('app-loading-state');
                }
                frame.contentWindow?.postMessage({ type: 'SPA_ALL_PAGES_LOADED' }, '*');
                if (frame.classList.contains('active')) {
                    try {
                        frame.contentWindow?.focus();
                    } catch (_focusErr) { /* ignore iframe focus error */ }
                }
            } catch (e) { /* ignore cross-origin or unready iframe */ }
        };

        document.querySelectorAll('.spa-view-frame').forEach(frame => {
            if (frame.contentDocument && frame.contentDocument.readyState === 'complete' && frame.src && !frame.src.endsWith('about:blank')) {
                applyThemeAndReady(frame);
            }
            frame.addEventListener('load', () => {
                if (frame.src && !frame.src.endsWith('about:blank')) {
                    applyThemeAndReady(frame);
                }
            });
        });
    }

    function getActiveOcrContext() {
        const activeFrame = document.querySelector('.spa-view-frame.active');
        if (!activeFrame) return null;
        try {
            const win = activeFrame.contentWindow;
            const doc = activeFrame.contentDocument || win?.document;
            const dz = doc?.getElementById('ocrDropzone');
            if (dz && typeof win?.processOcrImageFile === 'function') {
                return { win, dz };
            }
        } catch (_err) {
            /* ignore cross-origin or unready iframe */
        }
        return null;
    }

    function initSpaOcrForwarding() {
        document.addEventListener('paste', (e) => {
            const ctx = getActiveOcrContext();
            if (!ctx || ctx.dz.classList.contains('is-loading')) return;

            const file = typeof window.extractOcrImageFile === 'function'
                ? window.extractOcrImageFile(e.clipboardData || window.clipboardData)
                : null;
            if (file) {
                e.preventDefault();
                e.stopPropagation();
                ctx.win.processOcrImageFile(file, null);
            }
        });

        let shellDragDepth = 0;

        document.addEventListener('dragenter', (e) => {
            if (!window.dataTransferHasFiles?.(e.dataTransfer)) return;
            const ctx = getActiveOcrContext();
            if (!ctx) return;
            e.preventDefault();
            shellDragDepth += 1;
            if (!ctx.dz.classList.contains('is-loading')) {
                ctx.dz.classList.add('drag-over');
            }
        }, false);

        document.addEventListener('dragover', (e) => {
            if (!window.dataTransferHasFiles?.(e.dataTransfer)) return;
            const ctx = getActiveOcrContext();
            if (!ctx) return;
            e.preventDefault();
            if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
            if (!ctx.dz.classList.contains('is-loading')) {
                ctx.dz.classList.add('drag-over');
            }
        }, false);

        document.addEventListener('dragleave', (e) => {
            if (!window.dataTransferHasFiles?.(e.dataTransfer)) return;
            const ctx = getActiveOcrContext();
            shellDragDepth = Math.max(0, shellDragDepth - 1);
            if (shellDragDepth === 0 && ctx) {
                ctx.dz.classList.remove('drag-over');
            }
        }, false);

        window.addEventListener('dragend', () => {
            shellDragDepth = 0;
            const ctx = getActiveOcrContext();
            if (ctx) ctx.dz.classList.remove('drag-over');
        }, false);

        document.addEventListener('drop', (e) => {
            if (!window.dataTransferHasFiles?.(e.dataTransfer)) return;
            const ctx = getActiveOcrContext();
            if (!ctx) return;
            e.preventDefault();
            e.stopPropagation();
            shellDragDepth = 0;
            ctx.dz.classList.remove('drag-over');
            if (ctx.dz.classList.contains('is-loading')) return;

            const file = window.extractOcrImageFile?.(e.dataTransfer);
            if (file) {
                ctx.win.processOcrImageFile(file, null);
            }
        }, false);
    }

    function initSpaNavigation() {
        const sidebar = document.getElementById('sidebar');
        if (!sidebar) return;

        initFrameThemeSync();
        initSpaOcrForwarding();

        // Intercept all sidebar link clicks
        sidebar.addEventListener('click', (e) => {
            const link = e.target.closest('a[href]');
            if (!link) return;

            const href = link.getAttribute('href');
            if (!href || href === '#' || href.startsWith('javascript:')) {
                return;
            }

            try {
                const linkUrl = new URL(link.href, window.location.origin);
                const targetPath = linkUrl.pathname.replace(/\/+$/, '');
                const isSpaRoute = SPA_ROUTES.some(r => r.path === targetPath) || !!document.getElementById('view-' + targetPath.replace(/^\/+/, ''));

                if (isSpaRoute) {
                    e.preventDefault();
                    e.stopPropagation();
                    switchPage(targetPath, true);
                }
            } catch (err) {
                console.error('Error handling SPA navigation click:', err);
            }
        }, true);

        // Handle browser Back / Forward buttons
        window.addEventListener('popstate', (e) => {
            const path = e.state?.path || window.location.pathname;
            switchPage(path, false);
        });

        // Initial route setup
        const initialPath = window.initialRoutePath || window.location.pathname || '/main';
        switchPage(initialPath, false);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initSpaNavigation);
    } else {
        initSpaNavigation();
    }

    // Export globally for programmatic page switching
    window.spaNavigator = {
        switchTo: switchPage,
        getRoutes: () => [...SPA_ROUTES]
    };

    /**
     * Top-level Auth Expired Handler — Auto reload for fresh token (Zero Login Page)
     */
     function showAuthExpiredModal(message) {
         if (window.__kd_auth_refreshing) return;
         window.__kd_auth_refreshing = true;

         try {
             sessionStorage.clear();
             localStorage.removeItem('kd_departments_cache');
         } catch (e) {}

         // Tự động tải lại trang ngay lập tức để lấy token mới mà không cần trang login
        window.location.reload();
    }

    window.showAuthExpiredModal = showAuthExpiredModal;
})();
