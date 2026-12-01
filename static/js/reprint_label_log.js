/**
 * ==============================================================================
 * KDMES TOOL — REPRINT LABEL LOG CONTROLLER
 * Quản lý & Hiển thị Nhật ký in lại tem (reprint_label_log.txt)
 * Hiển thị bảng dạng chuẩn đồng bộ hoàn toàn với Postgres Deleted Data
 * Hỗ trợ Phân trang (30 dòng/trang), Tìm kiếm toàn cục, Xuất Excel
 * ==============================================================================
 */

(function () {
    'use strict';

    let allLogRecords = [];
    let currentFilteredRecords = [];
    const tableColumns = ['Thời gian in (UTC+7)', 'Location', 'IP', 'Người in', 'Barcode', 'Ghi chú'];
    const LOCATION_OPTIONS = ['KV1', 'KV2'];
    const PAGE_SIZE = 30;
    let currentPage = 1;
    let totalPages = 1;
    let clientSearchDebounceTimer = null;
    let selectedLocationFilter = '';
    let selectedFromDate = '';
    let selectedToDate = '';
    let flatpickrInstance = null;
    let hasFetchedData = false;
    let isFetching = false;

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initReprintLabelLog);
    } else {
        initReprintLabelLog();
    }

    function showStandbyPlaceholder() {
        const ph = document.getElementById('tableStandbyPlaceholder');
        const tbl = document.getElementById('reprintLogTable') || document.querySelector('.table-container table');
        const tbody = document.getElementById('tableBody');
        const footer = document.querySelector('.table-footer');
        const paginationNav = document.getElementById('paginationNav');
        if (tbody) tbody.innerHTML = '';
        if (ph) {
            ph.classList.remove('has-data');
            ph.style.display = '';
        }
        if (tbl) tbl.style.display = 'none';
        if (footer) footer.classList.add('hidden');
        if (paginationNav) paginationNav.innerHTML = '';
    }

    function hideStandbyPlaceholder() {
        const ph = document.getElementById('tableStandbyPlaceholder');
        const tbl = document.getElementById('reprintLogTable') || document.querySelector('.table-container table');
        if (ph) {
            ph.classList.add('has-data');
            ph.style.display = 'none';
        }
        if (tbl) tbl.style.display = '';
    }

    function initReprintLabelLog() {
        initControls();
        initLocationDropdown();
        initFlatpickr();
        setFiltersEnabled(false);
        setupExportHook();
        showStandbyPlaceholder();
    }

    function initFlatpickr() {
        const dateInput = document.getElementById('dateRange');
        const fromDateEl = document.getElementById('fromDate');
        const toDateEl = document.getElementById('toDate');

        if (!dateInput || typeof flatpickr === 'undefined') return;

        if (fromDateEl) fromDateEl.value = '';
        if (toDateEl) toDateEl.value = '';
        dateInput.value = '';

        flatpickrInstance = flatpickr(dateInput, {
            mode: 'range',
            dateFormat: 'Y-m-d',
            maxDate: 'today',
            allowInput: false,
            clickOpens: false,
            locale: {
                rangeSeparator: '     ',
                firstDayOfWeek: 1,
                weekdays: {
                    shorthand: ['CN', 'T2', 'T3', 'T4', 'T5', 'T6', 'T7'],
                    longhand: ['Chủ Nhật', 'Thứ Hai', 'Thứ Ba', 'Thứ Tư', 'Thứ Năm', 'Thứ Sáu', 'Thứ Bảy']
                },
                months: {
                    shorthand: ['Th1', 'Th2', 'Th3', 'Th4', 'Th5', 'Th6', 'Th7', 'Th8', 'Th9', 'Th10', 'Th11', 'Th12'],
                    longhand: ['Tháng 1', 'Tháng 2', 'Tháng 3', 'Tháng 4', 'Tháng 5', 'Tháng 6', 'Tháng 7', 'Tháng 8', 'Tháng 9', 'Tháng 10', 'Tháng 11', 'Tháng 12']
                }
            },
            onClose(selectedDates) {
                if (dateInput.disabled || !hasLoadedTableResults()) return;
                if (selectedDates.length === 1) {
                    const dateStr = formatDateToStr(selectedDates[0]);
                    selectedFromDate = dateStr;
                    selectedToDate = dateStr;
                    if (fromDateEl) fromDateEl.value = dateStr;
                    if (toDateEl) toDateEl.value = dateStr;
                    dateInput.value = dateStr;
                } else if (selectedDates.length === 2) {
                    selectedFromDate = formatDateToStr(selectedDates[0]);
                    selectedToDate = formatDateToStr(selectedDates[1]);
                    if (fromDateEl) fromDateEl.value = selectedFromDate;
                    if (toDateEl) toDateEl.value = selectedToDate;
                } else {
                    selectedFromDate = '';
                    selectedToDate = '';
                    if (fromDateEl) fromDateEl.value = '';
                    if (toDateEl) toDateEl.value = '';
                    dateInput.value = '';
                }

                applyFilters(true);
            }
        });

        dateInput.addEventListener('click', function () {
            if (dateInput.disabled) return;
            if (dateInput.value && flatpickrInstance) {
                flatpickrInstance.clear();
                selectedFromDate = '';
                selectedToDate = '';
                if (fromDateEl) fromDateEl.value = '';
                if (toDateEl) toDateEl.value = '';
                dateInput.value = '';
                applyFilters(true);
            }
        });
    }

    function formatDateToStr(date) {
        if (!date) return '';
        const y = date.getFullYear();
        const m = String(date.getMonth() + 1).padStart(2, '0');
        const d = String(date.getDate()).padStart(2, '0');
        return `${y}-${m}-${d}`;
    }

    function hasLoadedTableResults() {
        return !isFetching && hasFetchedData && allLogRecords.length > 0;
    }

    function setFiltersEnabled(enabled) {
        const isEnabled = Boolean(enabled);
        ['locationFilter', 'dateRange', 'clientSearch'].forEach((id) => {
            const el = document.getElementById(id);
            if (!el) return;
            el.disabled = !isEnabled;
            if (isEnabled) {
                el.removeAttribute('disabled');
            } else {
                el.setAttribute('disabled', '');
            }
        });

        const locationInput = document.getElementById('locationFilter');
        if (locationInput) {
            locationInput.style.cursor = isEnabled ? 'pointer' : 'not-allowed';
        }

        if (!isEnabled) {
            const dropdown = document.getElementById('location-filter-dropdown');
            if (dropdown) dropdown.classList.remove('show');
            if (typeof updateClientSearchFocusRing === 'function') {
                updateClientSearchFocusRing(false);
            }
            if (flatpickrInstance) {
                flatpickrInstance.close();
            }
        }

        if (flatpickrInstance) {
            flatpickrInstance.set('clickOpens', isEnabled);
        }
    }

    // Ghi đè hàm updateClientSearchState của main.js theo trạng thái dữ liệu đã tải
    window.updateClientSearchState = function () {
        setFiltersEnabled(hasLoadedTableResults());
    };

    function initControls() {
        const btnLoad = document.getElementById('btnLoad');
        const clientSearchInput = document.getElementById('clientSearch');

        if (btnLoad) {
            btnLoad.addEventListener('click', () => {
                fetchLogRecords();
            });
        }

        if (clientSearchInput) {
            clientSearchInput.addEventListener('input', () => {
                clearTimeout(clientSearchDebounceTimer);
                clientSearchDebounceTimer = setTimeout(() => {
                    applyFilters(true);
                }, 150);
            });
        }

        // Hook global customClientSearchHandler if main.js calls it
        window.customClientSearchHandler = function () {
            applyFilters(true);
        };
    }

    function initLocationDropdown() {
        const input = document.getElementById('locationFilter');
        const dropdown = document.getElementById('location-filter-dropdown');
        if (!input || !dropdown) return;

        const renderItems = () => {
            dropdown.innerHTML = '';
            const ordered = typeof window.prioritizeSelectedDropdownItems === 'function'
                ? window.prioritizeSelectedDropdownItems(LOCATION_OPTIONS, selectedLocationFilter)
                : LOCATION_OPTIONS;
            ordered.forEach((loc) => {
                const item = document.createElement('div');
                item.className = 'dropdown-item';
                if (loc === selectedLocationFilter) item.classList.add('selected');
                item.textContent = loc;
                item.addEventListener('mousedown', (e) => {
                    e.preventDefault();
                    selectedLocationFilter = loc;
                    input.value = loc;
                    input.closest('.input-box')?.classList.add('has-value');
                    dropdown.classList.remove('show');
                    input.blur();
                    applyFilters(true);
                });
                dropdown.appendChild(item);
            });
        };

        input.addEventListener('click', (e) => {
            e.stopPropagation();
            if (input.disabled) return;
            if (dropdown.classList.contains('show')) {
                dropdown.classList.remove('show');
                return;
            }
            renderItems();
            dropdown.scrollTop = 0;
            dropdown.classList.add('show');
        });

        input.addEventListener('input', () => {
            selectedLocationFilter = input.value.trim().toUpperCase();
            input.closest('.input-box')?.classList.toggle('has-value', Boolean(selectedLocationFilter));
            dropdown.classList.remove('show');
            applyFilters(true);
        });

        document.addEventListener('click', (e) => {
            if (!input.contains(e.target) && !dropdown.contains(e.target)) {
                dropdown.classList.remove('show');
            }
        });
    }

    function setupExportHook() {
        window.getPageExportData = function () {
            const rows = (currentFilteredRecords || []).map((rec) => [
                rec.timestamp || '',
                rec.location || '',
                rec.ip || '',
                rec.username || '',
                rec.barcode || '',
                rec.note || 'Thành công'
            ]);

            const nowStr = typeof getVietnamTimestamp === 'function' 
                ? getVietnamTimestamp() 
                : new Date().toISOString().slice(0, 10);

            return {
                rows: rows,
                columns: tableColumns,
                filename: `Reprint_Label_Log_${nowStr}.xlsx`,
                sheetName: 'Reprint_Log'
            };
        };
    }

    async function fetchLogRecords() {
        const btnLoad = document.getElementById('btnLoad');
        const loadIcon = document.getElementById('btnLoadIcon');
        const tableBody = document.getElementById('tableBody');

        isFetching = true;
        allLogRecords = [];
        hasFetchedData = false;
        setFiltersEnabled(false);

        if (btnLoad) btnLoad.disabled = true;
        if (loadIcon) loadIcon.classList.add('reprint-label-log-spin');

        if (typeof showTableLoadingState === 'function') {
            showTableLoadingState('Đang tải dữ liệu nhật ký in lại tem...', 6);
        } else {
            hideStandbyPlaceholder();
            if (typeof showTableSkeleton === 'function') {
                showTableSkeleton(6, 5);
            } else if (tableBody) {
                tableBody.innerHTML = `
                    <tr>
                        <td colspan="6" style="text-align: center; padding: 36px 16px; color: var(--color-text-muted, #94a3b8);">
                            <span class="material-symbols-outlined reprint-label-log-spin" style="font-size: 28px; vertical-align: middle;">sync</span>
                            <span style="margin-left: 8px;">Đang tải dữ liệu nhật ký in tem...</span>
                        </td>
                    </tr>
                `;
            }
        }

        try {
            const res = await fetch('/api/reprint-label-log/get-log', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({})
            });

            const data = await res.json();
            if (data && data.success) {
                allLogRecords = Array.isArray(data.records) ? data.records : [];
                hasFetchedData = allLogRecords.length > 0;
            } else {
                allLogRecords = [];
                hasFetchedData = false;
                const errMsg = (data && data.message) || 'Không thể đọc file log';
                if (typeof showToast === 'function') showToast(errMsg, 'error');
            }
        } catch (err) {
            console.error('[ReprintLabelLog] Fetch log error:', err);
            allLogRecords = [];
            hasFetchedData = false;
            if (typeof showToast === 'function') {
                showToast('Lỗi kết nối máy chủ khi đọc nhật ký in tem', 'error');
            }
        } finally {
            isFetching = false;
            if (btnLoad) btnLoad.disabled = false;
            if (loadIcon) loadIcon.classList.remove('reprint-label-log-spin');
            applyFilters(false);
            setFiltersEnabled(hasLoadedTableResults());
            document.body.classList.remove('app-loading-state');
        }
    }

    function applyFilters(resetToFirstPage = true) {
        const clientSearchInput = document.getElementById('clientSearch');
        const searchVal = (clientSearchInput ? clientSearchInput.value : '').trim().toLowerCase();

        currentFilteredRecords = allLogRecords.filter(item => {
            // Lọc theo Location (KV1 / KV2)
            if (selectedLocationFilter) {
                const itemLocation = (item.location || '').trim().toUpperCase();
                if (itemLocation !== selectedLocationFilter) {
                    return false;
                }
            }

            // Lọc theo khoảng ngày từ flatpickr
            if (selectedFromDate && selectedToDate) {
                const itemDate = (item.timestamp || '').slice(0, 10);
                if (!itemDate || itemDate < selectedFromDate || itemDate > selectedToDate) {
                    return false;
                }
            } else if (selectedFromDate) {
                const itemDate = (item.timestamp || '').slice(0, 10);
                if (!itemDate || itemDate !== selectedFromDate) {
                    return false;
                }
            }

            if (!searchVal) return true;

            const itemId = String(item.id || item.line_no || '');
            const itemLocation = (item.location || '').toLowerCase();
            const itemBarcode = (item.barcode || '').toLowerCase();
            const itemIp = (item.ip || '').toLowerCase();
            const itemUser = (item.username || '').toLowerCase();
            const itemTime = (item.timestamp || '').toLowerCase();
            const itemNote = (item.note || '').toLowerCase();
            const combined = `${itemId} ${itemLocation} ${itemTime} ${itemIp} ${itemUser} ${itemBarcode} ${itemNote}`;

            return combined.includes(searchVal);
        });

        // Cập nhật dữ liệu toàn cục để tương thích hệ thống
        if (typeof rawTableData !== 'undefined') {
            rawTableData = currentFilteredRecords;
            rawTableColumns = tableColumns;
        }
        if (typeof filteredTableData !== 'undefined') {
            filteredTableData = currentFilteredRecords;
        }

        totalPages = Math.max(1, Math.ceil(currentFilteredRecords.length / PAGE_SIZE));
        if (resetToFirstPage) {
            currentPage = 1;
        } else {
            currentPage = Math.min(Math.max(1, currentPage), totalPages);
        }

        renderCurrentPage();
    }

    function renderCurrentPage() {
        const rowCount = document.getElementById('rowCount');
        const tableFooter = document.querySelector('.table-footer');
        const paginationNav = document.getElementById('paginationNav');

        if (!hasFetchedData || allLogRecords.length === 0) {
            if (rowCount) rowCount.textContent = '0';
            showStandbyPlaceholder();
            return;
        }

        hideStandbyPlaceholder();

        const totalRecords = currentFilteredRecords.length;
        if (rowCount) {
            rowCount.textContent = totalRecords.toLocaleString('vi-VN');
        }

        if (tableFooter) {
            if (totalRecords > 0) {
                tableFooter.classList.remove('hidden');
            } else {
                tableFooter.classList.add('hidden');
            }
        }

        if (totalRecords === 0) {
            if (typeof displayTable === 'function') {
                displayTable([], tableColumns);
            }
            if (paginationNav) paginationNav.innerHTML = '';
            return;
        }

        const startIndex = (currentPage - 1) * PAGE_SIZE;
        const pageRecords = currentFilteredRecords.slice(startIndex, startIndex + PAGE_SIZE);

        const pageRows = pageRecords.map((item) => [
            item.timestamp || '-',
            item.location || '-',
            item.ip || 'Unknown',
            item.username || 'Unknown',
            item.barcode || '-',
            item.note || 'Thành công'
        ]);

        if (typeof displayTable === 'function') {
            displayTable(pageRows, tableColumns);
        }

        // Render phân trang đồng bộ với Postgres Deleted Data
        if (paginationNav) {
            if (typeof renderShadcnPagination === 'function') {
                renderShadcnPagination(paginationNav, currentPage, totalPages, (newPage) => {
                    currentPage = Math.min(Math.max(1, newPage), totalPages);
                    renderCurrentPage();
                    const tableScroll = document.querySelector('.table-scroll');
                    if (tableScroll) tableScroll.scrollTop = 0;
                });
            } else {
                renderSimplePagination(paginationNav);
            }
        }
    }

    function renderSimplePagination(container) {
        if (!container || totalPages <= 1) {
            if (container) container.innerHTML = '';
            return;
        }

        container.innerHTML = `
            <div style="display: flex; align-items: center; gap: 8px;">
                <button type="button" class="winx-btn winx-btn-ghost" style="padding: 4px 10px; font-size: 12px;" ${currentPage <= 1 ? 'disabled' : ''} id="btnPrevPage">
                    Trước
                </button>
                <span style="font-size: 13px; color: #cbd5e1;">Trang ${currentPage} / ${totalPages}</span>
                <button type="button" class="winx-btn winx-btn-ghost" style="padding: 4px 10px; font-size: 12px;" ${currentPage >= totalPages ? 'disabled' : ''} id="btnNextPage">
                    Sau
                </button>
            </div>
        `;

        const prev = document.getElementById('btnPrevPage');
        const next = document.getElementById('btnNextPage');
        if (prev) {
            prev.addEventListener('click', () => {
                if (currentPage > 1) {
                    currentPage--;
                    renderCurrentPage();
                }
            });
        }
        if (next) {
            next.addEventListener('click', () => {
                if (currentPage < totalPages) {
                    currentPage++;
                    renderCurrentPage();
                }
            });
        }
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
