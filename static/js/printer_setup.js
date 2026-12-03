/**
 * ==============================================================================
 * KDMES TOOL — PRINTER SETUP CONTROLLER
 * Quản lý & tra cứu cấu hình máy in MES từ xa (printers-manager.yaml trên 10.85)
 * ==============================================================================
 */

(function () {
    const currentServer = '198.1.10.85';
    let originalGroups = [];
    let currentGroups = [];
    let filteredGroups = [];
    let selectedFolder = '';
    let isLoading = false;
    let isSavingChanges = false;
    let isOpeningYaml = false;
    let activeRefreshOps = 0;
    let hideBadgeTimeout = null;

    function setRefreshSpinning(active) {
        activeRefreshOps = Math.max(0, activeRefreshOps + (active ? 1 : -1));
        const refreshIcon = document.getElementById('btnRefreshLogsIcon');
        const spinning = activeRefreshOps > 0;
        if (refreshIcon) refreshIcon.classList.toggle('btn-load-spin', spinning);
        updateClientSearchState();
    }

    // Quản lý stations & floating dropdown
    const availableStationsCache = {}; // folder -> array of stations
    let activeGroupIndexForAdd = null;
    let activeAnchorBtn = null;
    const newlyAddedStations = new Set();

    // Quản lý printers & floating dropdown
    const availablePrintersCache = {}; // folder -> array of { queue_name, status }
    let activeGroupIndexForPrinter = null;
    let activePrinterAnchorBtn = null;

    function hideStandbyPlaceholder() {
        const ph = document.getElementById('tableStandbyPlaceholder');
        const tbl = document.getElementById('printerSetupTable');
        const tableContainer = document.getElementById('printerSetupTableContainer') || document.querySelector('.table-container');
        if (ph) {
            ph.classList.add('has-data');
            ph.style.display = 'none';
        }
        if (tbl) {
            tbl.style.display = '';
        }
        if (tableContainer) {
            tableContainer.classList.remove('hidden');
            tableContainer.style.display = '';
        }
    }

    function showStandbyPlaceholder() {
        const ph = document.getElementById('tableStandbyPlaceholder');
        const tbl = document.getElementById('printerSetupTable');
        const tbody = document.getElementById('tableBody');
        const footer = document.getElementById('tableFooter');
        const tableContainer = document.getElementById('printerSetupTableContainer') || document.querySelector('.table-container');
        if (tbody) tbody.innerHTML = '';
        if (ph) {
            ph.classList.remove('has-data');
            ph.style.display = '';
        }
        if (tbl) {
            tbl.style.display = 'none';
        }
        if (footer) {
            footer.classList.add('hidden');
        }
        if (tableContainer) {
            tableContainer.classList.remove('hidden');
            tableContainer.style.display = '';
        }
    }
    document.addEventListener('DOMContentLoaded', initializePrinterSetup);

    function initializePrinterSetup() {
        const refreshBtn = document.getElementById('btnRefreshLogs');
        const folderSelect = document.getElementById('folderSelect');
        const searchInput = document.getElementById('clientSearch');

        // 1. Khởi tạo nhãn máy chủ ban đầu (198.1.10.85)
        updateServerBadgeUI();
        if (!selectedFolder) {
            showStandbyPlaceholder();
        }

        // 2. Quản lý trạng thái ô tìm kiếm clientSearch (chỉ enable khi đã chọn thư mục và có dữ liệu)
        updateClientSearchState();
        window.updateClientSearchState = function () {
            updateClientSearchState();
        };
        window.customClientSearchHandler = function (keyword) {
            applyClientSearch(keyword);
        };

        // 3. Khởi tạo custom folder dropdown & lắng nghe chọn thư mục máy in
        initFolderCustomDropdown();

        if (folderSelect) {
            folderSelect.addEventListener('change', (e) => {
                selectedFolder = e.target.value;
                const label = document.getElementById('folderSelectedLabel');
                const menu = document.getElementById('folderDropdownMenu');
                if (label) {
                    label.textContent = selectedFolder || '-- Chọn thư mục máy in (KV2) --';
                }
                if (menu) {
                    menu.querySelectorAll('.folder-menu-item').forEach(it => {
                        it.classList.toggle('is-selected', it.dataset.value === selectedFolder);
                    });
                }
                const tableContainer = document.getElementById('printerSetupTableContainer') || document.querySelector('.table-container');
                if (selectedFolder) {
                    hideStandbyPlaceholder();
                    fetchPrintersConfig(selectedFolder);
                } else {
                    showStandbyPlaceholder();
                    currentGroups = [];
                    originalGroups = [];
                    updateClientSearchState();
                }
            });
        }
    /**
     * Khởi tạo custom folder dropdown UI với padding và spacing rộng rãi, hiện đại
     */
    function initFolderCustomDropdown() {
        const wrapper = document.getElementById('folderDropdownWrapper');
        const menu = document.getElementById('folderDropdownMenu');
        const label = document.getElementById('folderSelectedLabel');
        const select = document.getElementById('folderSelect');
        if (!wrapper || !menu || !select) return;

        function openMenu() {
            wrapper.classList.add('is-open');
            menu.classList.add('show');
            wrapper.setAttribute('aria-expanded', 'true');
            window.scrollSelectedDropdownItemToTop?.(menu, '.folder-menu-item.is-selected');
        }

        function closeMenu() {
            wrapper.classList.remove('is-open');
            menu.classList.remove('show');
            wrapper.setAttribute('aria-expanded', 'false');
            menu.querySelectorAll('.folder-menu-item').forEach(it => it.classList.remove('highlight'));
        }

        function toggleMenu() {
            if (menu.classList.contains('show')) {
                closeMenu();
            } else {
                openMenu();
            }
        }

        wrapper.addEventListener('click', (e) => {
            const item = e.target.closest('.folder-menu-item');
            if (item) {
                const val = item.dataset.value;
                if (!val) {
                    closeMenu();
                    return;
                }
                const text = item.querySelector('.item-text')?.textContent || val;
                selectFolder(val, text);
                return;
            }
            toggleMenu();
        });

        function selectFolder(val, text) {
            select.value = val;
            if (label) label.textContent = text || val;
            menu.querySelectorAll('.folder-menu-item').forEach(it => {
                it.classList.toggle('is-selected', it.dataset.value === val);
            });
            closeMenu();
            select.dispatchEvent(new Event('change', { bubbles: true }));
        }

        // Đóng khi click ngoài
        document.addEventListener('click', (e) => {
            if (!wrapper.contains(e.target)) {
                closeMenu();
            }
        });

        // Đóng khi ấn Escape
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && menu.classList.contains('show')) {
                closeMenu();
            }
        });

        // Điều hướng bằng phím
        wrapper.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' || e.key === ' ') {
                if (!menu.classList.contains('show')) {
                    e.preventDefault();
                    openMenu();
                } else {
                    const highlighted = menu.querySelector('.folder-menu-item.highlight');
                    if (highlighted && highlighted.dataset.value) {
                        e.preventDefault();
                        selectFolder(highlighted.dataset.value, highlighted.querySelector('.item-text')?.textContent || highlighted.dataset.value);
                    }
                }
            } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                e.preventDefault();
                if (!menu.classList.contains('show')) {
                    openMenu();
                    return;
                }
                const items = Array.from(menu.querySelectorAll('.folder-menu-item:not(.is-placeholder)'));
                const activeIdx = items.findIndex(it => it.classList.contains('highlight') || it.classList.contains('is-selected'));
                let nextIdx = e.key === 'ArrowDown' ? activeIdx + 1 : activeIdx - 1;
                if (nextIdx < 0) nextIdx = items.length - 1;
                if (nextIdx >= items.length) nextIdx = 0;
                items.forEach((it, idx) => {
                    it.classList.toggle('highlight', idx === nextIdx);
                });
                const target = items[nextIdx];
                if (target) {
                    target.scrollIntoView({ block: 'nearest' });
                }
            }
        });

        // Đồng bộ giá trị khởi tạo nếu có
        if (select.value) {
            const activeItem = menu.querySelector(`.folder-menu-item[data-value="${select.value}"]`);
            if (activeItem) {
                activeItem.classList.add('is-selected');
                if (label) label.textContent = activeItem.querySelector('.item-text')?.textContent || select.value;
            }
        }
    }


                // Nút xem nội dung file printers-manager.yaml
        const btnOpenPrintersYaml = document.getElementById('btnOpenPrintersYaml');
        if (btnOpenPrintersYaml) {
            btnOpenPrintersYaml.addEventListener('click', async () => {
                if (!hasLoadedTableData() || isOpeningYaml) return;
                const folder = selectedFolder || (folderSelect ? folderSelect.value : '');
                if (!folder) {
                    Toast.warning('Cảnh báo', 'Vui lòng chọn một thư mục máy in (p5300_ic, p8300, p8400, p9100) để xem printers-manager.yaml');
                    if (folderSelect) folderSelect.focus();
                    return;
                }

                showStepBadge(`Đang tải printers-manager.yaml (${folder})...`, 'sync', 'progress');
                isOpeningYaml = true;
                updateClientSearchState();

                try {
                    const res = await apiFetch('/api/printer-setup/printers', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ folder, server: currentServer }),
                        showErrorToast: false
                    });

                    if (!res || !res.success || !res.raw_yaml) {
                        Toast.error('Lỗi', res?.message || 'Không thể đọc nội dung printers-manager.yaml');
                        showStepBadge('Lỗi tải printers-manager.yaml', 'error', 'error');
                        return;
                    }

                    showStepBadge(`Đã tải printers-manager.yaml (${folder})`, 'check_circle', 'success');
                    if (typeof openYamlViewerModal === 'function') {
                        openYamlViewerModal(`printers-manager.yaml (${folder})`, res.raw_yaml, res.yaml_path || `KV2/${folder}/assets/services/printers/printers-manager.yaml`);
                    } else if (typeof showDetailsModal === 'function') {
                        showDetailsModal({
                            'File': res.yaml_path || `KV2/${folder}/printers-manager.yaml`,
                            'Folder': folder,
                            'Content': res.raw_yaml
                        });
                    }
                } catch (err) {
                    Toast.error('Lỗi', `Lỗi kết nối tải printers-manager.yaml: ${err.message}`);
                    showStepBadge('Lỗi kết nối tải printers-manager.yaml', 'error', 'error');
                } finally {
                    isOpeningYaml = false;
                    updateClientSearchState();
                }
            });
        }

        // 4. Nút làm mới
        if (refreshBtn) {
            refreshBtn.addEventListener('click', () => {
                checkServerStatus(true);
                if (selectedFolder) {
                    fetchPrintersConfig(selectedFolder, true);
                }
            });
        }

        // 5. Ô tìm kiếm
        if (searchInput) {
            searchInput.addEventListener('input', () => {
                applyClientSearch(searchInput.value);
            });
        }

        // 6. Chặn double click trên bảng mở detailsModal
        const tbody = document.getElementById('tableBody');
        if (tbody) {
            tbody.addEventListener('dblclick', (e) => {
                e.preventDefault();
                e.stopPropagation();
                e.stopImmediatePropagation();
            }, true);
        }

        // 7. Khởi tạo các bộ điều khiển Station Floating Dropdown, Printer Floating Dropdown, Add Group, Undo, SaveHold
        initFloatingDropdown();
        initPrinterFloatingDropdown();
        initAddGroupButton();
        initUndoButton();
        initSaveHoldButton();
        checkDirtyAndUpdateFooter();

        // 8. Tự động kiểm tra trạng thái máy chủ (tận dụng cache từ Bypass nếu có)
        checkServerStatus(false);
    }

    /**
     * Cập nhật giao diện badge máy chủ đích
     */
    function updateServerBadgeUI() {
        const labelEl = document.getElementById('currentServerLabel');
        if (labelEl) {
            labelEl.textContent = `root@${currentServer}`;
        }
    }

    /**
     * Kiểm tra trạng thái máy chủ
     */
    async function checkServerStatus(forceRefresh = false) {
        setRefreshSpinning(true);
        showStepBadge(`Đang kiểm tra root@${currentServer}...`, 'sync', 'progress');

        let showedTableLoading = false;
        if (forceRefresh && !selectedFolder && !isLoading && typeof showTableLoadingState === 'function') {
            showTableLoadingState(`Đang làm mới trạng thái máy chủ root@${currentServer}...`, 3);
            showedTableLoading = true;
        }

        try {
            const fetchFn = (window.top && window.top.getBypassServerStatus)
                || window.getBypassServerStatus
                || (async (server, force) => {
                    const res = await fetch(`/api/bypass/status?server=${encodeURIComponent(server)}`);
                    return await res.json();
                });

            const data = await fetchFn(currentServer, forceRefresh);

            if (data && data.success) {
                showStepBadge(`Đã kết nối root@${currentServer}`, 'check_circle', 'success');
                hideStepBadgeAfterDelay(4000);
            } else {
                showStepBadge(`Lỗi kết nối root@${currentServer}`, 'error', 'error');
                hideStepBadgeAfterDelay(5000);
            }
        } catch (err) {
            console.error('[PRINTER_SETUP] Lỗi kiểm tra máy chủ:', err);
            showStepBadge(`Lỗi kết nối root@${currentServer}`, 'error', 'error');
            hideStepBadgeAfterDelay(5000);
        } finally {
            setRefreshSpinning(false);
            if (showedTableLoading && !selectedFolder && !isLoading) {
                showStandbyPlaceholder();
            }
        }
    }

    /**
     * Tải cấu hình printers-manager.yaml theo folder
     */
    async function fetchPrintersConfig(folder, isRefresh = false) {
        if (!folder) return;
        isLoading = true;
        currentGroups = [];
        originalGroups = [];
        setRefreshSpinning(true);
        updateClientSearchState();

        showStepBadge(`Đang đọc cấu hình (${folder})...`, 'sync', 'progress');
        showTableLoading(folder);
        closeStationFloatingDropdown();
        closePrinterFloatingDropdown();

        try {
            const res = await fetch(`/api/printer-setup/printers?folder=${encodeURIComponent(folder)}&server=${encodeURIComponent(currentServer)}`);
            const data = await res.json();

            if (data.success) {
                currentGroups = data.groups || [];
                originalGroups = JSON.parse(JSON.stringify(currentGroups));
                newlyAddedStations.clear();
                checkDirtyAndUpdateFooter();

                const totalSt = data.total_stations || sumStations(currentGroups);

                renderTable(currentGroups);
                applyClientSearch(document.getElementById('clientSearch')?.value || '');

                const successMsg = `Đã nạp ${currentGroups.length} nhóm máy in (${totalSt} trạm) - ${folder}`;
                showStepBadge(successMsg, 'check_circle', 'success');
                hideStepBadgeAfterDelay(5000);

                if (isRefresh && typeof Toast !== 'undefined') {
                    Toast.success('Thành công', `Đã làm mới cấu hình máy in cho ${folder}`);
                }
            } else {
                currentGroups = [];
                originalGroups = [];
                newlyAddedStations.clear();
                checkDirtyAndUpdateFooter();

                renderTable([]);
                showTableError(data.message || `Không thể tải cấu hình máy in ${folder}`);

                showStepBadge(`Lỗi đọc file (${folder})`, 'error', 'error');
                hideStepBadgeAfterDelay(5000);

                if (typeof Toast !== 'undefined') {
                    Toast.error('Lỗi', data.message || `Không tìm thấy file printers-manager.yaml`);
                }
            }
        } catch (err) {
            console.error('[PRINTER_SETUP] Lỗi nạp cấu hình máy in:', err);
            currentGroups = [];
            originalGroups = [];
            newlyAddedStations.clear();
            checkDirtyAndUpdateFooter();

            renderTable([]);
            showTableError('Lỗi kết nối tới máy chủ khi tải cấu hình máy in');

            showStepBadge(`Lỗi kết nối (${folder})`, 'error', 'error');
            hideStepBadgeAfterDelay(5000);

            if (typeof Toast !== 'undefined') {
                Toast.error('Lỗi kết nối', 'Không thể gửi yêu cầu tới máy chủ MES');
            }
        } finally {
            isLoading = false;
            setRefreshSpinning(false);
            updateClientSearchState();
        }
    }

    function sumStations(groups) {
        return groups.reduce((acc, g) => acc + (Array.isArray(g.stations) ? g.stations.length : 1), 0);
    }

    /**
     * Render dữ liệu vào Table
     */
    function renderTable(groups) {
        const tbody = document.getElementById('tableBody');
        const footer = document.getElementById('tableFooter');
        const rowCountEl = document.getElementById('rowCount');
        const stationBadgeEl = document.getElementById('stationCountBadge');
        if (!tbody) return;

        hideStandbyPlaceholder();
        filteredGroups = groups;

        if (!groups || groups.length === 0) {
            tbody.innerHTML = `
                <tr>
                    <td colspan="3" class="printer-setup-empty-state">
                        <div class="empty-placeholder-box">
                            <span class="material-symbols-outlined empty-icon">search_off</span>
                            <span class="empty-title">Không có dữ liệu máy in phù hợp</span>
                            <span class="empty-subtitle">Không tìm thấy nhóm máy in hoặc công đoạn nào</span>
                        </div>
                    </td>
                </tr>
            `;
            if (footer) footer.classList.add('hidden');
            if (rowCountEl) rowCountEl.textContent = '0';
            if (stationBadgeEl) {
                stationBadgeEl.textContent = '';
                stationBadgeEl.style.display = 'none';
            }
            return;
        }

        let html = '';
        let totalStationsCount = 0;

        groups.forEach((group, index) => {
            const rawStations = Array.isArray(group.stations) ? group.stations : [group.stations];
            const stations = rawStations.filter(s => s != null && String(s).trim() !== '');
            totalStationsCount += stations.length;

            const realIndex = currentGroups.indexOf(group);
            const targetGroupIndex = realIndex !== -1 ? realIndex : index;

            const stationsHtml = stations.map(st => {
                const safeSt = escapeHtml(String(st).trim());
                const isNew = newlyAddedStations.has(`${targetGroupIndex}:${safeSt}`);
                return `
                    <div class="station-row ${isNew ? 'newly-added' : ''}" data-station="${safeSt}">
                        <span class="station-code">${safeSt}</span>
                        ${isNew ? '<span class="station-new-tag">Mới</span>' : ''}
                        <button type="button" class="btn-remove-station" data-group-index="${targetGroupIndex}" data-station="${safeSt}" title="Xóa station ${safeSt} khỏi nhóm này" aria-label="Xóa station">
                            <span class="material-symbols-outlined">close</span>
                        </button>
                    </div>
                `;
            }).join('');

            const rawPrinter = String(group.printerName || '').trim();
            const hasPrinter = Boolean(rawPrinter && rawPrinter !== '--');
            const curPrinter = hasPrinter ? rawPrinter : 'Chưa chọn máy in';
            const defPrinter = String(group.defaultPrinterName || '').trim();
            const isCustom = hasPrinter && (Boolean(group.isCustomPrinter) || (defPrinter !== '' && defPrinter !== '--' && curPrinter !== defPrinter));
            const safePrinter = escapeHtml(curPrinter);
            const safeDefault = escapeHtml(defPrinter || curPrinter);
            const isNewGroup = Boolean(group.isNewGroup);

            html += `
                <tr data-group-index="${targetGroupIndex}" class="${isNewGroup ? 'is-new-group' : ''}">
                    <td style="text-align: center; font-weight: 600; color: var(--color-text-muted);">${index + 1}${isNewGroup ? '<span class="station-new-tag" style="margin-left: 4px;">Mới</span>' : ''}</td>
                    <td>
                        <div class="stations-cell-wrapper">
                            ${stationsHtml || '<span style="color: var(--color-text-muted); font-size: 11.5px; font-style: italic;">Chưa có trạm</span>'}
                            <button type="button" class="btn-add-station" data-group-index="${targetGroupIndex}" title="Thêm station vào nhóm này" aria-label="Thêm station">
                                <span class="material-symbols-outlined">add</span>
                            </button>
                        </div>
                    </td>
                    <td>
                        <div class="printer-cell-wrapper">
                            <div class="printer-badge-group">
                                <span class="printer-name-tag ${isCustom ? 'is-custom' : ''} ${!hasPrinter ? 'is-empty' : ''}">
                                    <span class="material-symbols-outlined printer-icon">print</span>
                                    <span class="printer-name-text">${safePrinter}</span>
                                </span>
                                ${isCustom ? `
                                    <button type="button" class="btn-return-default-printer" data-group-index="${targetGroupIndex}" title="Khôi phục máy in mặc định (${safeDefault})" aria-label="Khôi phục mặc định">
                                        <span class="material-symbols-outlined">replay</span>
                                    </button>
                                ` : ''}
                            </div>
                            <button type="button" class="btn-change-printer" data-group-index="${targetGroupIndex}" title="Chọn máy in từ danh sách CUPS" aria-label="Đổi máy in">
                                <span class="material-symbols-outlined">edit</span>
                            </button>
                            ${isNewGroup ? `
                                <button type="button" class="btn-remove-new-group" data-group-index="${targetGroupIndex}" title="Xóa nhóm mới chưa lưu" aria-label="Xóa nhóm mới">
                                    <span class="material-symbols-outlined">delete</span>
                                </button>
                            ` : ''}
                        </div>
                    </td>
                </tr>
            `;
        });

        tbody.innerHTML = html;

        if (footer) footer.classList.remove('hidden');
        if (rowCountEl) rowCountEl.textContent = String(groups.length);
        if (stationBadgeEl) {
            stationBadgeEl.textContent = `Tổng số: ${totalStationsCount} trạm`;
            stationBadgeEl.style.display = 'inline-flex';
        }
        updateClientSearchState();

        if (typeof window.updateTableStickyOffsets === 'function') {
            window.updateTableStickyOffsets();
        }
    }

    /**
     * Lọc nhanh bảng theo từ khóa
     */
    function applyClientSearch(keyword) {
        const kw = (keyword || '').trim().toLowerCase();
        if (!kw) {
            renderTable(currentGroups);
            return;
        }

        const matched = currentGroups.filter(g => {
            const pMatch = (g.printerName || '').toLowerCase().includes(kw);
            const stMatch = Array.isArray(g.stations)
                ? g.stations.some(s => String(s || '').toLowerCase().includes(kw))
                : String(g.stations || '').toLowerCase().includes(kw);
            return pMatch || stMatch;
        });

        renderTable(matched);
    }

    /**
     * Khởi tạo Floating Dropdown cho việc thêm Station
     */
    function initFloatingDropdown() {
        const tbody = document.getElementById('tableBody');
        const dropdown = document.getElementById('stationFloatingDropdown');
        const searchInput = document.getElementById('stationDropdownSearch');
        const clearBtn = document.getElementById('stationDropdownClearSearch');
        const listEl = document.getElementById('stationDropdownList');
        if (!tbody || !dropdown) return;

        // Bắt sự kiện click trên các nút của từng dòng trong bảng
        tbody.addEventListener('click', (e) => {
            // 1. Xóa station khỏi nhóm
            const removeBtn = e.target.closest('.btn-remove-station');
            if (removeBtn) {
                e.preventDefault();
                e.stopPropagation();

                const groupIndex = parseInt(removeBtn.dataset.groupIndex, 10);
                const stationName = (removeBtn.dataset.station || '').trim();

                if (isNaN(groupIndex) || !stationName || !currentGroups[groupIndex]) return;

                const rawStations = Array.isArray(currentGroups[groupIndex].stations) 
                    ? currentGroups[groupIndex].stations 
                    : [currentGroups[groupIndex].stations];

                const validStations = rawStations.filter(st => st != null && String(st).trim() !== '');
                if (validStations.length <= 1) {
                    if (typeof Toast !== 'undefined' && Toast.warning) {
                        Toast.warning(
                            'Không thể xóa station duy nhất',
                            `Nhóm #${groupIndex + 1} chỉ còn 1 máy (${stationName}). Vui lòng đổi Printer Name thay vì xóa máy khỏi nhóm.`
                        );
                    }
                    const row = removeBtn.closest('tr');
                    const printerCellWrap = row ? row.querySelector('.printer-cell-wrapper') : null;
                    if (printerCellWrap) {
                        printerCellWrap.classList.remove('printer-cell-shake');
                        void printerCellWrap.offsetWidth;
                        printerCellWrap.classList.add('printer-cell-shake');
                        printerCellWrap.addEventListener('animationend', () => {
                            printerCellWrap.classList.remove('printer-cell-shake');
                        }, { once: true });
                    }
                    return;
                }

                currentGroups[groupIndex].stations = rawStations.filter(
                    st => String(st || '').trim() !== stationName
                );

                // Xóa khỏi newlyAddedStations nếu trước đó vừa thêm
                newlyAddedStations.delete(`${groupIndex}:${stationName}`);

                // Cập nhật lại giao diện và kiểm tra trạng thái dirty (hiện Save / Undo)
                closeStationFloatingDropdown();
                renderTable(currentGroups);
                checkDirtyAndUpdateFooter();
                return;
            }

            // 2. Bấm nút '+' ở mỗi dòng để mở station dropdown
            const addBtn = e.target.closest('.btn-add-station');
            if (addBtn) {
                e.preventDefault();
                e.stopPropagation();
                closePrinterFloatingDropdown();
                const groupIndex = parseInt(addBtn.dataset.groupIndex, 10);
                toggleStationFloatingDropdown(groupIndex, addBtn);
                return;
            }

            // 3. Bấm nút return default printer để khôi phục máy in mặc định
            const returnBtn = e.target.closest('.btn-return-default-printer');
            if (returnBtn) {
                e.preventDefault();
                e.stopPropagation();
                const groupIndex = parseInt(returnBtn.dataset.groupIndex, 10);
                if (isNaN(groupIndex) || !currentGroups[groupIndex]) return;
                const defP = currentGroups[groupIndex].defaultPrinterName || currentGroups[groupIndex].printerName;
                currentGroups[groupIndex].printerName = defP;
                currentGroups[groupIndex].isCustomPrinter = false;
                closePrinterFloatingDropdown();
                closeStationFloatingDropdown();
                renderTable(currentGroups);
                checkDirtyAndUpdateFooter();
                if (typeof Toast !== 'undefined' && Toast.info) {
                    Toast.info('Đã hoàn tác máy in', `Đã khôi phục máy in mặc định (${defP}) cho nhóm #${groupIndex + 1}`);
                }
                return;
            }

            // 4. Bấm nút đổi máy in để mở printer floating dropdown
            const changePrinterBtn = e.target.closest('.btn-change-printer');
            if (changePrinterBtn) {
                e.preventDefault();
                e.stopPropagation();
                closeStationFloatingDropdown();
                const groupIndex = parseInt(changePrinterBtn.dataset.groupIndex, 10);
                togglePrinterFloatingDropdown(groupIndex, changePrinterBtn);
                return;
            }

            // 5. Xóa nhóm máy in mới chưa lưu
            const removeNewGroupBtn = e.target.closest('.btn-remove-new-group');
            if (removeNewGroupBtn) {
                e.preventDefault();
                e.stopPropagation();
                const groupIndex = parseInt(removeNewGroupBtn.dataset.groupIndex, 10);
                removeNewPrinterGroup(groupIndex);
                return;
            }
        });

        // Tìm kiếm trong floating dropdown
        if (searchInput) {
            searchInput.addEventListener('input', () => {
                if (clearBtn) clearBtn.style.display = searchInput.value ? 'inline-flex' : 'none';
                filterAndRenderDropdownStations();
            });
        }

        // Xóa text tìm kiếm
        if (clearBtn) {
            clearBtn.addEventListener('click', (e) => {
                e.stopPropagation();
                if (searchInput) {
                    searchInput.value = '';
                    clearBtn.style.display = 'none';
                    filterAndRenderDropdownStations();
                    searchInput.focus();
                }
            });
        }

        // Chọn station từ list
        if (listEl) {
            listEl.addEventListener('click', (e) => {
                const item = e.target.closest('.station-dropdown-item');
                if (!item || item.classList.contains('is-disabled')) return;
                e.preventDefault();
                e.stopPropagation();

                const stationName = item.dataset.station;
                if (stationName && activeGroupIndexForAdd != null) {
                    addStationToGroup(activeGroupIndexForAdd, stationName);
                    closeStationFloatingDropdown();
                }
            });
        }

        // Bấm ngoài để đóng
        document.addEventListener('click', (e) => {
            if (dropdown.style.display === 'none') return;
            if (!dropdown.contains(e.target) && !e.target.closest('.btn-add-station')) {
                closeStationFloatingDropdown();
            }
        });

        // Phím Escape để đóng
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && dropdown.style.display !== 'none') {
                closeStationFloatingDropdown();
            }
        });

        // Căn chỉnh khi scroll / resize
        window.addEventListener('scroll', () => {
            if (activeAnchorBtn && dropdown.style.display !== 'none') {
                positionFloatingDropdown(activeAnchorBtn);
            }
        }, { passive: true });

        window.addEventListener('resize', () => {
            if (activeAnchorBtn && dropdown.style.display !== 'none') {
                positionFloatingDropdown(activeAnchorBtn);
            }
        }, { passive: true });
    }

    /**
     * Bật/Tắt Floating Dropdown
     */
    async function toggleStationFloatingDropdown(groupIndex, anchorBtn) {
        const dropdown = document.getElementById('stationFloatingDropdown');
        if (!dropdown) return;

        if (dropdown.style.display !== 'none' && activeGroupIndexForAdd === groupIndex) {
            closeStationFloatingDropdown();
            return;
        }

        activeGroupIndexForAdd = groupIndex;
        activeAnchorBtn = anchorBtn;

        dropdown.style.display = 'flex';
        positionFloatingDropdown(anchorBtn);

        const searchInput = document.getElementById('stationDropdownSearch');
        const clearBtn = document.getElementById('stationDropdownClearSearch');
        if (searchInput) {
            searchInput.value = '';
            if (clearBtn) clearBtn.style.display = 'none';
            setTimeout(() => searchInput.focus(), 30);
        }

        const currentStations = availableStationsCache[selectedFolder];
        if (currentStations == null) {
            await loadAvailableStations(selectedFolder);
        } else {
            filterAndRenderDropdownStations();
        }
    }

    function closeStationFloatingDropdown() {
        const dropdown = document.getElementById('stationFloatingDropdown');
        if (dropdown) dropdown.style.display = 'none';
        activeGroupIndexForAdd = null;
        activeAnchorBtn = null;
    }

    function positionFloatingDropdown(anchorBtn) {
        const dropdown = document.getElementById('stationFloatingDropdown');
        if (!dropdown || !anchorBtn) return;

        const rect = anchorBtn.getBoundingClientRect();
        const dropdownWidth = 290;
        const dropdownHeight = dropdown.offsetHeight || 300;

        let top = rect.bottom + 4;
        let left = rect.left;

        if (top + dropdownHeight > window.innerHeight - 10) {
            top = Math.max(10, rect.top - dropdownHeight - 4);
        }

        if (left + dropdownWidth > window.innerWidth - 10) {
            left = Math.max(10, window.innerWidth - dropdownWidth - 10);
        }

        dropdown.style.top = `${top}px`;
        dropdown.style.left = `${left}px`;
    }

    /**
     * Gọi API lấy danh sách stations từ kvmes.station theo folder hiện tại
     */
    async function loadAvailableStations(folder) {
        const targetFolder = folder || selectedFolder || '';
        const listEl = document.getElementById('stationDropdownList');
        const emptyEl = document.getElementById('stationDropdownEmpty');
        if (emptyEl) emptyEl.style.display = 'none';
        if (listEl) {
            listEl.innerHTML = `
                <div style="padding: 24px; text-align: center; color: var(--color-text-muted);">
                    <span class="material-symbols-outlined" style="animation: akStepSpin 1s infinite linear; font-size: 24px; color: var(--color-text-accent, #3DD5C0);">progress_activity</span>
                    <div style="margin-top: 6px; font-size: 12px;">Đang tải danh sách station...</div>
                </div>
            `;
        }

        try {
            const url = targetFolder 
                ? `/api/printer-setup/available-stations?folder=${encodeURIComponent(targetFolder)}`
                : '/api/printer-setup/available-stations';
            const res = await fetch(url);
            const data = await res.json();
            if (data.success && Array.isArray(data.stations)) {
                availableStationsCache[targetFolder] = data.stations;
                filterAndRenderDropdownStations();
            } else {
                if (listEl) {
                    listEl.innerHTML = `
                        <div style="padding: 16px; text-align: center; color: #fb7185; font-size: 12px;">
                            ${escapeHtml(data.message || 'Không thể tải danh sách station')}
                        </div>
                    `;
                }
            }
        } catch (err) {
            console.error('[PRINTER_SETUP] Lỗi tải stations:', err);
            if (listEl) {
                listEl.innerHTML = `
                    <div style="padding: 16px; text-align: center; color: #fb7185; font-size: 12px;">
                        Lỗi kết nối khi tải danh sách station
                    </div>
                `;
            }
        }
    }

    /**
     * Lọc và render danh sách station trong floating dropdown
     */
    function filterAndRenderDropdownStations() {
        const listEl = document.getElementById('stationDropdownList');
        const emptyEl = document.getElementById('stationDropdownEmpty');
        const searchInput = document.getElementById('stationDropdownSearch');
        const currentStations = availableStationsCache[selectedFolder] || [];
        if (!listEl) return;

        // Thu thập tất cả các station đã tồn tại trong TOÀN BỘ các nhóm máy in
        const existingStationsMap = new Map(); // stationUpper -> groupIndex
        currentGroups.forEach((g, gIdx) => {
            const raw = Array.isArray(g.stations) ? g.stations : [g.stations];
            raw.forEach(s => {
                if (s) {
                    const key = String(s).trim().toUpperCase();
                    if (!existingStationsMap.has(key)) {
                        existingStationsMap.set(key, gIdx);
                    }
                }
            });
        });

        const kw = (searchInput?.value || '').trim().toUpperCase();
        const filtered = currentStations.filter(st => !kw || st.toUpperCase().includes(kw));

        if (filtered.length === 0) {
            listEl.innerHTML = '';
            if (emptyEl) emptyEl.style.display = 'flex';
            return;
        }

        if (emptyEl) emptyEl.style.display = 'none';

        // Đưa các station khả dụng lên đầu, các station đã có (is-disabled) xuống cuối danh sách
        const enabledStations = [];
        const disabledStations = [];

        filtered.forEach(st => {
            if (existingStationsMap.has(st.toUpperCase())) {
                disabledStations.push(st);
            } else {
                enabledStations.push(st);
            }
        });

        const sortedStations = enabledStations.concat(disabledStations);

        const html = sortedStations.map(st => {
            const stUpper = st.toUpperCase();
            const existingInGroupIdx = existingStationsMap.get(stUpper);
            const isAlready = existingInGroupIdx !== undefined;
            const tooltip = isAlready 
                ? (existingInGroupIdx === activeGroupIndexForAdd 
                    ? 'Station đã có trong nhóm này' 
                    : `Station đã có trong nhóm #${existingInGroupIdx + 1}`)
                : 'Bấm để thêm station';

            return `
                <div class="station-dropdown-item ${isAlready ? 'is-disabled' : ''}" data-station="${escapeHtml(st)}" title="${escapeHtml(tooltip)}">
                    <span class="station-name">${escapeHtml(st)}</span>
                </div>
            `;
        }).join('');

        listEl.innerHTML = html;
    }

    /**
     * Thêm station vào nhóm
     */
    function addStationToGroup(groupIndex, stationName) {
        const group = currentGroups[groupIndex];
        if (!group) return;

        if (!Array.isArray(group.stations)) {
            group.stations = group.stations != null ? [group.stations] : [];
        }

        // Kiểm tra tránh trùng lặp trong toàn bộ các nhóm
        for (let i = 0; i < currentGroups.length; i++) {
            const g = currentGroups[i];
            const gStations = Array.isArray(g.stations) ? g.stations : [g.stations];
            if (gStations.some(s => String(s || '').trim().toUpperCase() === stationName.toUpperCase())) {
                if (typeof Toast !== 'undefined') {
                    Toast.warning('Trùng lặp', `Station ${stationName} đã có trong nhóm #${i + 1}`);
                }
                return;
            }
        }

        group.stations.push(stationName);
        newlyAddedStations.add(`${groupIndex}:${stationName}`);

        renderTable(currentGroups);
        checkDirtyAndUpdateFooter();

        if (typeof Toast !== 'undefined') {
            Toast.success('Đã thêm station', `Đã thêm ${stationName} vào nhóm #${groupIndex + 1}`);
        }
    }

    /**
     * Khởi tạo Floating Dropdown cho việc chọn Máy in từ CUPS
     */
    function initPrinterFloatingDropdown() {
        const dropdown = document.getElementById('printerFloatingDropdown');
        const searchInput = document.getElementById('printerDropdownSearch');
        const clearBtn = document.getElementById('printerDropdownClearSearch');
        const listEl = document.getElementById('printerDropdownList');
        if (!dropdown) return;

        // Tìm kiếm trong printer floating dropdown
        if (searchInput) {
            searchInput.addEventListener('input', () => {
                if (clearBtn) clearBtn.style.display = searchInput.value ? 'inline-flex' : 'none';
                filterAndRenderDropdownPrinters();
            });
        }

        // Xóa text tìm kiếm
        if (clearBtn) {
            clearBtn.addEventListener('click', (e) => {
                e.stopPropagation();
                if (searchInput) {
                    searchInput.value = '';
                    clearBtn.style.display = 'none';
                    filterAndRenderDropdownPrinters();
                    searchInput.focus();
                }
            });
        }

        // Chọn printer từ list
        if (listEl) {
            listEl.addEventListener('click', (e) => {
                const item = e.target.closest('.printer-dropdown-item');
                if (!item) return;
                e.preventDefault();
                e.stopPropagation();

                const printerName = item.dataset.printer;
                if (printerName && activeGroupIndexForPrinter != null) {
                    selectPrinterForGroup(activeGroupIndexForPrinter, printerName);
                }
            });
        }

        // Bấm ngoài để đóng
        document.addEventListener('click', (e) => {
            if (dropdown.style.display === 'none') return;
            if (!dropdown.contains(e.target) && !e.target.closest('.btn-change-printer')) {
                closePrinterFloatingDropdown();
            }
        });

        // Phím Escape để đóng
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && dropdown.style.display !== 'none') {
                closePrinterFloatingDropdown();
            }
        });

        // Căn chỉnh khi scroll / resize
        window.addEventListener('scroll', () => {
            if (activePrinterAnchorBtn && dropdown.style.display !== 'none') {
                positionPrinterFloatingDropdown(activePrinterAnchorBtn);
            }
        }, { passive: true });

        window.addEventListener('resize', () => {
            if (activePrinterAnchorBtn && dropdown.style.display !== 'none') {
                positionPrinterFloatingDropdown(activePrinterAnchorBtn);
            }
        }, { passive: true });
    }

    /**
     * Bật/Tắt Printer Floating Dropdown
     */
    async function togglePrinterFloatingDropdown(groupIndex, anchorBtn) {
        const dropdown = document.getElementById('printerFloatingDropdown');
        if (!dropdown) return;

        if (dropdown.style.display !== 'none' && activeGroupIndexForPrinter === groupIndex) {
            closePrinterFloatingDropdown();
            return;
        }

        closeStationFloatingDropdown();

        activeGroupIndexForPrinter = groupIndex;
        activePrinterAnchorBtn = anchorBtn;

        dropdown.style.display = 'flex';
        positionPrinterFloatingDropdown(anchorBtn);

        const searchInput = document.getElementById('printerDropdownSearch');
        const clearBtn = document.getElementById('printerDropdownClearSearch');
        if (searchInput) {
            searchInput.value = '';
            if (clearBtn) clearBtn.style.display = 'none';
            setTimeout(() => searchInput.focus(), 30);
        }

        const currentPrinters = availablePrintersCache[selectedFolder];
        if (currentPrinters == null) {
            await loadAvailablePrinters(selectedFolder);
        } else {
            filterAndRenderDropdownPrinters();
        }
    }

    function closePrinterFloatingDropdown() {
        const dropdown = document.getElementById('printerFloatingDropdown');
        if (dropdown) dropdown.style.display = 'none';
        activeGroupIndexForPrinter = null;
        activePrinterAnchorBtn = null;
    }

    function positionPrinterFloatingDropdown(anchorBtn) {
        const dropdown = document.getElementById('printerFloatingDropdown');
        if (!dropdown || !anchorBtn) return;

        const rect = anchorBtn.getBoundingClientRect();
        const dropdownWidth = Math.ceil(dropdown.getBoundingClientRect().width) || dropdown.offsetWidth || 260;
        const dropdownHeight = dropdown.offsetHeight || 300;

        let top = rect.bottom + 4;
        let left = rect.left - dropdownWidth + rect.width;

        if (top + dropdownHeight > window.innerHeight - 10) {
            top = Math.max(10, rect.top - dropdownHeight - 4);
        }

        if (left < 10) {
            left = Math.max(10, rect.left);
        }

        if (left + dropdownWidth > window.innerWidth - 10) {
            left = Math.max(10, window.innerWidth - dropdownWidth - 10);
        }

        dropdown.style.top = `${top}px`;
        dropdown.style.left = `${left}px`;
    }

    /**
     * Gọi API lấy danh sách máy in CUPS theo folder hiện tại
     */
    async function loadAvailablePrinters(folder) {
        const targetFolder = folder || selectedFolder || '';
        const listEl = document.getElementById('printerDropdownList');
        const emptyEl = document.getElementById('printerDropdownEmpty');
        if (emptyEl) emptyEl.style.display = 'none';
        if (listEl) {
            listEl.innerHTML = `
                <div style="padding: 24px; text-align: center; color: var(--color-text-muted);">
                    <span class="material-symbols-outlined" style="animation: akStepSpin 1s infinite linear; font-size: 24px; color: var(--color-text-accent, #3DD5C0);">progress_activity</span>
                    <div style="margin-top: 6px; font-size: 12px;">Đang tải danh sách máy in từ CUPS...</div>
                </div>
            `;
        }

        try {
            const url = targetFolder 
                ? `/api/printer-setup/available-printers?folder=${encodeURIComponent(targetFolder)}`
                : '/api/printer-setup/available-printers';
            const res = await fetch(url);
            const data = await res.json();
            if (data.success && Array.isArray(data.printers)) {
                availablePrintersCache[targetFolder] = data.printers;
                filterAndRenderDropdownPrinters();
            } else {
                if (listEl) {
                    listEl.innerHTML = `
                        <div style="padding: 16px; text-align: center; color: #fb7185; font-size: 12px;">
                            ${escapeHtml(data.message || 'Không thể tải danh sách máy in')}
                        </div>
                    `;
                }
            }
        } catch (err) {
            console.error('[PRINTER_SETUP] Lỗi tải printers:', err);
            if (listEl) {
                listEl.innerHTML = `
                    <div style="padding: 16px; text-align: center; color: #fb7185; font-size: 12px;">
                        Lỗi kết nối khi tải danh sách máy in CUPS
                    </div>
                `;
            }
        }
    }

    /**
     * Lọc và render danh sách máy in trong floating dropdown
     */
    function filterAndRenderDropdownPrinters() {
        const listEl = document.getElementById('printerDropdownList');
        const emptyEl = document.getElementById('printerDropdownEmpty');
        const searchInput = document.getElementById('printerDropdownSearch');
        const currentPrinters = availablePrintersCache[selectedFolder] || [];
        if (!listEl) return;

        // Thu thập các máy in đang được sử dụng ở các nhóm
        const inUsePrintersMap = new Map(); // printerNameUpper -> array of group indices
        currentGroups.forEach((g, gIdx) => {
            const p = String(g.printerName || '').trim();
            if (p && p !== '--') {
                const key = p.toUpperCase();
                if (!inUsePrintersMap.has(key)) {
                    inUsePrintersMap.set(key, []);
                }
                inUsePrintersMap.get(key).push(gIdx);
            }
        });

        const kw = (searchInput?.value || '').trim().toUpperCase();
        const filtered = currentPrinters.filter(p => !kw || p.queue_name.toUpperCase().includes(kw));

        if (filtered.length === 0) {
            listEl.innerHTML = '';
            if (emptyEl) emptyEl.style.display = 'flex';
            const dropdown = document.getElementById('printerFloatingDropdown');
            if (activePrinterAnchorBtn && dropdown && dropdown.style.display !== 'none') {
                positionPrinterFloatingDropdown(activePrinterAnchorBtn);
            }
            return;
        }

        if (emptyEl) emptyEl.style.display = 'none';

        // Sắp xếp: Máy in đang chọn của nhóm này lên đầu, còn lại sắp xếp theo tên A-Z
        const sortedPrinters = [...filtered].sort((a, b) => {
            const aUpper = a.queue_name.toUpperCase();
            const bUpper = b.queue_name.toUpperCase();
            const aIsCurrent = inUsePrintersMap.get(aUpper)?.includes(activeGroupIndexForPrinter) ? 1 : 0;
            const bIsCurrent = inUsePrintersMap.get(bUpper)?.includes(activeGroupIndexForPrinter) ? 1 : 0;
            if (aIsCurrent !== bIsCurrent) return bIsCurrent - aIsCurrent;
            return a.queue_name.localeCompare(b.queue_name);
        });

        const html = sortedPrinters.map(p => {
            const pUpper = p.queue_name.toUpperCase();
            const inUseGroups = inUsePrintersMap.get(pUpper) || [];
            const isCurrentGroup = inUseGroups.includes(activeGroupIndexForPrinter);
            const otherGroups = inUseGroups.filter(idx => idx !== activeGroupIndexForPrinter);

            const rawStatus = String(p.status || 'Idle').trim();
            const isIdle = rawStatus.toLowerCase() === 'idle';
            const statusText = isIdle ? 'Idle' : 'Error';
            const statusClass = isIdle ? 'is-idle' : 'is-error';
            const errorSuffix = isIdle ? '' : ` [Lỗi: ${rawStatus}]`;

            let tooltip;
            if (isCurrentGroup) {
                tooltip = `Máy in đang được chọn cho nhóm này${errorSuffix}`;
            } else if (otherGroups.length > 0) {
                const groupLabels = otherGroups.map(idx => `#${idx + 1}`).join(', ');
                tooltip = `Máy in đang được gán cho nhóm ${groupLabels} (vẫn có thể chọn cho nhóm này)${errorSuffix}`;
            } else {
                tooltip = isIdle ? 'Chọn máy in (Sẵn sàng)' : `Máy in đang bị lỗi: ${rawStatus}`;
            }

            return `
                <div class="printer-dropdown-item ${isCurrentGroup ? 'is-selected' : ''}" data-printer="${escapeHtml(p.queue_name)}" title="${escapeHtml(tooltip)}">
                    <div class="printer-dropdown-item-main">
                        <span class="material-symbols-outlined printer-item-icon">print</span>
                        <span class="printer-queue-name">${escapeHtml(p.queue_name)}</span>
                    </div>
                    <div class="printer-dropdown-item-meta">
                        <span class="printer-status-badge ${statusClass}" title="${isIdle ? 'Trạng thái: Sẵn sàng (Idle)' : escapeHtml('Lỗi máy in: ' + rawStatus)}">${statusText}</span>
                    </div>
                </div>
            `;
        }).join('');

        listEl.innerHTML = html;
        const dropdown = document.getElementById('printerFloatingDropdown');
        if (activePrinterAnchorBtn && dropdown && dropdown.style.display !== 'none') {
            positionPrinterFloatingDropdown(activePrinterAnchorBtn);
        }
    }

    /**
     * Gán máy in cho nhóm
     */
    function selectPrinterForGroup(groupIndex, printerName) {
        const group = currentGroups[groupIndex];
        if (!group) return;

        if (group.printerName === printerName) {
            closePrinterFloatingDropdown();
            return;
        }

        if (group.isNewGroup && !group.defaultPrinterName) {
            group.defaultPrinterName = printerName;
            group.isCustomPrinter = false;
        } else {
            const def = group.defaultPrinterName || group.printerName;
            group.isCustomPrinter = (printerName !== def);
        }
        group.printerName = printerName;

        closePrinterFloatingDropdown();
        renderTable(currentGroups);
        checkDirtyAndUpdateFooter();

        if (typeof Toast !== 'undefined' && Toast.success) {
            Toast.success('Đã chọn máy in', `Đã gán ${printerName} cho nhóm #${groupIndex + 1}`);
        }
    }

    function initAddGroupButton() {
        const btnAdd = document.getElementById('btnAddPrinterGroup');
        if (!btnAdd) return;
        btnAdd.addEventListener('click', () => {
            if (btnAdd.disabled) return;
            addNewPrinterGroup();
        });
    }

    function addNewPrinterGroup() {
        if (!selectedFolder || isLoading || isSavingChanges) return;

        const searchInput = document.getElementById('clientSearch');
        if (searchInput && searchInput.value.trim() !== '') {
            searchInput.value = '';
        }

        closeStationFloatingDropdown();
        closePrinterFloatingDropdown();

        currentGroups.push({
            stations: [],
            printerName: '',
            defaultPrinterName: '',
            isCustomPrinter: false,
            isNewGroup: true
        });

        renderTable(currentGroups);
        checkDirtyAndUpdateFooter();

        const tableScroll = document.querySelector('.printer-setup-table-scroll');
        if (tableScroll) {
            tableScroll.scrollTo({ top: tableScroll.scrollHeight, behavior: 'smooth' });
        }

        if (typeof Toast !== 'undefined' && Toast.info) {
            Toast.info('Đã thêm nhóm mới', 'Chọn trạm (nút +) và máy in (nút sửa) rồi nhấn giữ để lưu');
        }
    }

    function removeNewPrinterGroup(groupIndex) {
        if (isNaN(groupIndex) || !currentGroups[groupIndex] || !currentGroups[groupIndex].isNewGroup) return;

        currentGroups.splice(groupIndex, 1);

        const nextAdded = new Set();
        newlyAddedStations.forEach((key) => {
            const sepIdx = key.indexOf(':');
            if (sepIdx === -1) return;
            const idx = parseInt(key.slice(0, sepIdx), 10);
            const st = key.slice(sepIdx + 1);
            if (idx < groupIndex) nextAdded.add(`${idx}:${st}`);
            else if (idx > groupIndex) nextAdded.add(`${idx - 1}:${st}`);
        });
        newlyAddedStations.clear();
        nextAdded.forEach(k => newlyAddedStations.add(k));

        closeStationFloatingDropdown();
        closePrinterFloatingDropdown();
        renderTable(currentGroups);
        checkDirtyAndUpdateFooter();
    }

    function getIncompleteNewGroupReason() {
        for (let i = 0; i < currentGroups.length; i++) {
            const g = currentGroups[i];
            if (!g || !g.isNewGroup) continue;
            const stations = (Array.isArray(g.stations) ? g.stations : [g.stations])
                .filter(s => s != null && String(s).trim() !== '');
            if (stations.length === 0) {
                return `Nhóm #${i + 1} chưa có station nào`;
            }
            const pName = String(g.printerName || '').trim();
            if (!pName || pName === '--') {
                return `Nhóm #${i + 1} chưa chọn máy in`;
            }
        }
        return null;
    }

    /**
     * Kiểm tra trạng thái thay đổi và cập nhật hiển thị nút Undo, SaveHold
     */
    function checkDirtyAndUpdateFooter() {
        const btnSave = document.getElementById('btnSaveHold');
        const btnUndo = document.getElementById('btnUndoChanges');
        const isHoldBusy = Boolean(btnSave && btnSave.dataset.holdBusy === 'true');
        const dirty = isDirtyState();
        const disabled = !dirty || isSavingChanges || isHoldBusy;
        const incompleteReason = getIncompleteNewGroupReason();

        if (btnSave) {
            btnSave.style.display = 'inline-flex';
            if (!isHoldBusy) {
                btnSave.disabled = disabled || Boolean(incompleteReason);
                btnSave.title = incompleteReason || '';
            }
        }
        if (btnUndo) {
            btnUndo.style.display = 'inline-flex';
            btnUndo.disabled = disabled;
        }
    }

    function isDirtyState() {
        if (!originalGroups || originalGroups.length === 0) return false;
        if (currentGroups.length !== originalGroups.length) return true;

        for (let i = 0; i < currentGroups.length; i++) {
            const curG = currentGroups[i];
            const origG = originalGroups[i];

            // 1. So sánh printerName
            const curP = String(curG.printerName || '').trim();
            const origP = String(origG.printerName || '').trim();
            if (curP !== origP) return true;

            // 2. So sánh stations
            const curSt = Array.isArray(curG.stations) ? curG.stations : [curG.stations];
            const origSt = Array.isArray(origG.stations) ? origG.stations : [origG.stations];

            if (curSt.length !== origSt.length) return true;

            const setOrig = new Set(origSt.map(s => String(s || '').trim().toUpperCase()));
            for (const s of curSt) {
                if (!setOrig.has(String(s || '').trim().toUpperCase())) return true;
            }
        }
        return false;
    }

    /**
     * Khởi tạo nút Undo
     */
    function initUndoButton() {
        const btnUndo = document.getElementById('btnUndoChanges');
        if (!btnUndo) return;

        btnUndo.addEventListener('click', () => {
            if (btnUndo.disabled) return;
            currentGroups = JSON.parse(JSON.stringify(originalGroups));
            newlyAddedStations.clear();
            closeStationFloatingDropdown();
            closePrinterFloatingDropdown();
            renderTable(currentGroups);
            checkDirtyAndUpdateFooter();

            if (typeof Toast !== 'undefined' && Toast.info) {
                Toast.info('Đã hoàn tác', 'Đã khôi phục lại cấu hình máy in và stations ban đầu');
            }
        });
    }

    /**
     * Khởi tạo nút SaveHold (Giữ chuột 3 giây)
     */
    function initSaveHoldButton() {
        const btn = document.getElementById('btnSaveHold');
        if (!btn || !window.HoldButton) return;

        window.HoldButton.init(btn, {
            idleLabel: 'Hold to save',
            waitingLabel: 'Keep holding...',
            confirmedLabel: 'Saved',
            theme: 'emerald',
            dialogTitle: 'Xác nhận lưu cấu hình máy in?',
            dialogConfirmLabel: 'Save',
            onSettled: () => checkDirtyAndUpdateFooter()
        });

        btn.addEventListener('holdconfirm', (e) => {
            if (isSavingChanges) return;
            const promise = executeSaveHold();
            if (e.detail && typeof e.detail.waitUntil === 'function') {
                e.detail.waitUntil(promise);
            }
        });
    }

    /**
     * Thực thi lưu thay đổi cấu hình vào printers-manager.yaml trên server MES
     */
    async function executeSaveHold() {
        if (isSavingChanges) return;
        if (!selectedFolder) {
            if (typeof Toast !== 'undefined' && Toast.warning) {
                Toast.warning('Chưa chọn thư mục', 'Vui lòng chọn thư mục máy in trước khi lưu');
            }
            return;
        }

        const incompleteReason = getIncompleteNewGroupReason();
        if (incompleteReason) {
            if (typeof Toast !== 'undefined' && Toast.warning) {
                Toast.warning('Chưa đủ thông tin nhóm mới', incompleteReason);
            }
            return;
        }

        const btnUndo = document.getElementById('btnUndoChanges');
        isSavingChanges = true;
        if (btnUndo) btnUndo.disabled = true;

        showStepBadge(`Đang lưu printers-manager.yaml (${selectedFolder})...`, 'sync', 'progress');

        try {
            const payload = {
                folder: selectedFolder,
                groups: currentGroups,
                server: currentServer || '198.1.10.85'
            };

            const res = await fetch('/api/printer-setup/save-printers', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'Accept': 'application/json'
                },
                body: JSON.stringify(payload)
            });

            const data = await res.json();

            if (data.success) {
                currentGroups.forEach(g => {
                    if (g && g.isNewGroup) delete g.isNewGroup;
                });
                originalGroups = JSON.parse(JSON.stringify(currentGroups));
                newlyAddedStations.clear();
                closeStationFloatingDropdown();
                closePrinterFloatingDropdown();
                renderTable(currentGroups);

                const cName = data.container_name || `mesage_kv2_${selectedFolder}`;
                const cStat = data.container_status || 'Up';
                const isRunning = data.is_running !== false && data.restart_success !== false;

                if (isRunning) {
                    if (typeof Toast !== 'undefined' && Toast.success) {
                        Toast.success('Lưu & Khởi động thành công', `Đã lưu file và khởi động lại ${cName} (${cStat})`);
                    }
                    showStepBadge(`${cName}: ${cStat}`, 'check_circle', 'success');
                    hideStepBadgeAfterDelay(8000);
                } else {
                    if (typeof Toast !== 'undefined' && Toast.warning) {
                        Toast.warning('Cảnh báo container', data.message || `Đã lưu file nhưng container ${cName} đang ở trạng thái ${cStat}`);
                    }
                    showStepBadge(`${cName}: ${cStat}`, 'warning', 'error');
                }

                if (data.docker_ps) {
                    console.log(`[PRINTER_SETUP] Trạng thái docker ps (${cName}):\n`, data.docker_ps);
                    const badge = document.getElementById('containerStatusBadge');
                    if (badge) badge.title = data.docker_ps;
                }
            } else {
                if (typeof Toast !== 'undefined' && Toast.error) {
                    Toast.error('Lưu thất bại', data.message || 'Không thể lưu file printers-manager.yaml');
                }
                showStepBadge(`Lỗi lưu file (${selectedFolder})`, 'error', 'error');
            }
        } catch (err) {
            console.error('[PRINTER_SETUP] Lỗi khi lưu cấu hình:', err);
            if (typeof Toast !== 'undefined' && Toast.error) {
                Toast.error('Lỗi kết nối', 'Không thể gửi yêu cầu lưu cấu hình tới server');
            }
            showStepBadge(`Lỗi kết nối khi lưu (${selectedFolder})`, 'error', 'error');
        } finally {
            isSavingChanges = false;
            checkDirtyAndUpdateFooter();
        }
    }

    /**
     * Hiển thị trạng thái Loading trong Table
     */
    function showTableLoading(folder) {
        if (typeof showTableLoadingState === 'function') {
            showTableLoadingState(`Đang tải cấu hình máy in (${folder}) từ root@${currentServer}...`, 3);
            return;
        }
        const tbody = document.getElementById('tableBody');
        const footer = document.getElementById('tableFooter');
        if (!tbody) return;

        tbody.innerHTML = `
            <tr class="table-loading-row">
                <td colspan="3" style="text-align: center; padding: 48px 16px; color: var(--color-text-muted);">
                    <span class="material-symbols-outlined account-loading-spin" style="font-size: 36px; width: 36px; height: 36px; line-height: 36px; display: inline-block; margin: 0 auto 12px; color: var(--color-text-accent, #3DD5C0);">progress_activity</span>
                    <div style="font-size: 14px; font-weight: 500;">Đang tải cấu hình máy in (${escapeHtml(folder)}) từ root@${escapeHtml(currentServer)}...</div>
                </td>
            </tr>
        `;
        if (footer) footer.classList.add('hidden');
    }

    /**
     * Hiển thị trạng thái Lỗi trong Table
     */
    function showTableError(msg) {
        const tbody = document.getElementById('tableBody');
        const footer = document.getElementById('tableFooter');
        if (!tbody) return;

        tbody.innerHTML = `
            <tr>
                <td colspan="3" class="printer-setup-empty-state">
                    <div class="empty-placeholder-box">
                        <span class="material-symbols-outlined empty-icon" style="color: #f43f5e;">error</span>
                        <span class="empty-title" style="color: #fb7185;">Không thể tải cấu hình</span>
                        <span class="empty-subtitle">${escapeHtml(msg)}</span>
                    </div>
                </td>
            </tr>
        `;
        if (footer) footer.classList.add('hidden');
    }

    /**
     * Hiển thị Live Step Badge
     */
    function showStepBadge(text, icon = 'sync', type = 'info') {
        const badge = document.getElementById('containerStatusBadge');
        const iconEl = document.getElementById('stepBadgeIcon');
        const textEl = document.getElementById('containerStatusText');
        if (!badge || !textEl) return;

        if (hideBadgeTimeout) {
            clearTimeout(hideBadgeTimeout);
            hideBadgeTimeout = null;
        }

        badge.classList.remove('is-step-info', 'is-step-success', 'is-step-error', 'is-step-progress', 'fade-out');
        badge.classList.add(`is-step-${type}`);

        if (iconEl && icon) {
            const safeIcon = (type === 'progress' && !['sync', 'progress_activity', 'refresh'].includes(icon))
                ? 'sync'
                : icon;
            iconEl.textContent = safeIcon;
        }

        textEl.textContent = text;
        badge.style.display = 'inline-flex';
        badge.style.opacity = '1';
    }

    function hideStepBadgeAfterDelay(delay = 4000) {
        if (hideBadgeTimeout) clearTimeout(hideBadgeTimeout);
        hideBadgeTimeout = setTimeout(() => {
            const badge = document.getElementById('containerStatusBadge');
            if (badge) {
                badge.classList.add('fade-out');
                setTimeout(() => {
                    badge.style.display = 'none';
                    badge.classList.remove('fade-out');
                }, 350);
            }
        }, delay);
    }

    function hasLoadedTableData() {
        return Boolean(!isLoading && selectedFolder && Array.isArray(currentGroups) && currentGroups.length > 0);
    }

    function syncDisabledControl(el, shouldDisable) {
        if (!el) return;
        el.disabled = shouldDisable;
        if (shouldDisable) {
            el.setAttribute('disabled', '');
        } else {
            el.removeAttribute('disabled');
        }
    }

    function updateClientSearchState() {
        const canUseControls = hasLoadedTableData();
        const searchInput = document.getElementById('clientSearch');
        const refreshBtn = document.getElementById('btnRefreshLogs');
        const btnOpenYaml = document.getElementById('btnOpenPrintersYaml');
        const btnAddGroup = document.getElementById('btnAddPrinterGroup');

        if (searchInput) {
            syncDisabledControl(searchInput, !canUseControls);
            if (!canUseControls) {
                searchInput.value = '';
            }
        }
        syncDisabledControl(refreshBtn, !canUseControls || activeRefreshOps > 0);
        syncDisabledControl(btnOpenYaml, !canUseControls || isOpeningYaml);
        syncDisabledControl(btnAddGroup, !canUseControls || isSavingChanges);
    }

    function escapeHtml(str) {
        if (!str) return '';
        return String(str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }
})();
