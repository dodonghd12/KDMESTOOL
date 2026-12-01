/**
 * ==============================================================================
 * KDMES TOOL — POSTGRES DELETED DATA CONTROLLER
 * Truy vấn & Lọc dữ liệu PostgreSQL bị xóa (Audit Log) và Xuất câu lệnh Insert Query
 * Hỗ trợ Phân trang (shadcn/ui Pagination) & Tìm kiếm toàn cục trên tất cả các trang
 * ==============================================================================
 */

let allFetchedRecords = [];
let currentFilteredRecords = [];
let tableColumns = ['Table', 'Time', 'client_ip', 'Database', 'Data'];
let selectedTableFilter = '';
let selectedFromDate = '';
let selectedToDate = '';
let flatpickrInstance = null;

// Pagination State (1-based for user display, clamped, 0-based for slicing)
const PAGE_SIZE = 30;
let currentPage = 1;
let totalPages = 1;

/**
 * Chuyển đổi số trang 1-based (người dùng) sang page index 0-based (backend/offset slice).
 * DUY NHẤT một nơi trong code thực hiện việc chuyển đổi này.
 * @param {number} page1 - Số trang 1-based (>= 1)
 * @returns {number} - Page index 0-based (>= 0)
 */
function toZeroBasedPageIndex(page1) {
    return Math.max(0, (parseInt(page1, 10) || 1) - 1);
}

function calculateTotalPages(totalRecords, pageSize) {
    if (!totalRecords || totalRecords <= 0) return 1;
    return Math.ceil(totalRecords / pageSize);
}

function clampPage(page, total) {
    if (total <= 0) return 1;
    return Math.min(Math.max(1, page), total);
}

const AUDIT_TABLES = [
    'material_resource',
    'work_order',
    'collect_record',
    'feed_record',
    'batch',
    'defective_code',
    'defective_records',
    'recipe',
    'recipe_process_definition'
];

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initializePostgresDeletedData);
} else {
    initializePostgresDeletedData();
}

let hasFetchedData = false;
let isFetching = false;

function hasLoadedTableResults() {
    return !isFetching && allFetchedRecords.length > 0;
}

function setFiltersEnabled(enabled) {
    const isEnabled = Boolean(enabled);
    ['table_filter', 'dateRange', 'clientSearch'].forEach(id => {
        const el = document.getElementById(id);
        if (!el) return;
        el.disabled = !isEnabled;
        if (isEnabled) {
            el.removeAttribute('disabled');
        } else {
            el.setAttribute('disabled', '');
        }
    });

    if (!isEnabled) {
        const dropdown = document.getElementById('table-filter-dropdown');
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

function showStandbyPlaceholder() {
    const ph = document.getElementById('tableStandbyPlaceholder');
    const tbl = document.getElementById('postgresTable') || document.querySelector('.table-container table');
    const tbody = document.getElementById('tableBody');
    const footer = document.querySelector('.table-footer');
    const paginationNav = document.getElementById('paginationNav');
    if (tbody) {
        tbody.innerHTML = '';
    }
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
    if (paginationNav) {
        paginationNav.classList.add('hidden');
    }
}

function hideStandbyPlaceholder() {
    const ph = document.getElementById('tableStandbyPlaceholder');
    const tbl = document.getElementById('postgresTable') || document.querySelector('.table-container table');
    if (ph) {
        ph.classList.add('has-data');
        ph.style.display = 'none';
    }
    if (tbl) {
        tbl.style.display = '';
    }
}

function initializePostgresDeletedData() {
    initControls();
    initDatePicker();
    initTableDropdown();
    setFiltersEnabled(false);

    // Hook custom search handler cho main.js clientSearch
    window.customClientSearchHandler = function () {
        applyAllFilters(true);
    };

    // Hook cung cấp dữ liệu xuất Excel toàn bộ trang (All Pages / Filtered Records)
    window.getPageExportData = function () {
        return {
            rows: currentFilteredRecords,
            columns: tableColumns,
            filename: 'KDMES_Postgres_Deleted_Data_' + (typeof getVietnamTimestamp === 'function' ? getVietnamTimestamp() : new Date().toISOString().slice(0, 10)) + '.xlsx',
            sheetName: 'Postgres_Deleted_Data'
        };
    };

    // Khởi tạo bảng ban đầu ở trạng thái chờ (Standby Placeholder)
    showStandbyPlaceholder();
}

function resetAllFiltersAndTable() {
    // 1. Reset filter & pagination variables
    selectedTableFilter = '';
    selectedFromDate = '';
    selectedToDate = '';
    currentPage = 1;
    totalPages = 1;

    // 2. Reset DOM controls
    const tableInput = document.getElementById('table_filter');
    if (tableInput) {
        tableInput.value = '';
        const box = tableInput.closest('.input-box');
        if (box) box.classList.remove('has-value');
    }

    const dateInput = document.getElementById('dateRange');
    const fromDateEl = document.getElementById('fromDate');
    const toDateEl = document.getElementById('toDate');
    if (flatpickrInstance) {
        flatpickrInstance.clear(false);
    }
    if (dateInput) {
        dateInput.value = '';
        const box = dateInput.closest('.input-box');
        if (box) box.classList.remove('has-value');
    }
    if (fromDateEl) fromDateEl.value = '';
    if (toDateEl) toDateEl.value = '';

    const searchInput = document.getElementById('clientSearch');
    if (searchInput) {
        searchInput.value = '';
        const box = searchInput.closest('.input-wrapper, .input-box');
        if (box) box.classList.remove('has-value');
    }

    // 3. Clear table container state & pagination nav
    allFetchedRecords = [];
    currentFilteredRecords = [];
    rawTableData = [];
    const thead = document.getElementById('tableHead');
    const tbody = document.getElementById('tableBody');
    const rowCount = document.getElementById('rowCount');
    if (thead) thead.innerHTML = '';
    if (tbody) tbody.innerHTML = '';
    if (rowCount) rowCount.textContent = '0';

    const paginationNav = document.getElementById('paginationNav');
    if (paginationNav) {
        paginationNav.innerHTML = '';
        paginationNav.classList.add('hidden');
    }

    const tableFooter = document.querySelector('.table-footer');
    if (tableFooter) tableFooter.classList.add('hidden');

    const insertBtn = document.getElementById('btnInsertQuery');
    if (insertBtn) insertBtn.disabled = true;

    setFiltersEnabled(false);
}

function initControls() {
    const loadBtn = document.getElementById('btnLoad') || document.getElementById('btnCheckDeletedData');
    if (loadBtn) {
        loadBtn.addEventListener('click', () => {
            resetAllFiltersAndTable();
            fetchDeletedRecordsLog();
            fetchAuditSlotStatus();
        });
    }

    const searchInput = document.getElementById('clientSearch');
    if (searchInput) {
        searchInput.addEventListener('input', () => {
            applyAllFilters(true);
        });
    }

    // Chỉ bật clientSearch sau khi Load API trả kết quả hiển thị trong table container
    window.updateClientSearchState = function () {
        const input = document.getElementById('clientSearch');
        if (!input) return;
        const enabled = hasLoadedTableResults();
        input.disabled = !enabled;
        if (enabled) {
            input.removeAttribute('disabled');
        } else {
            input.setAttribute('disabled', '');
            if (typeof clearInputBox === 'function') {
                clearInputBox(input);
            }
            if (typeof updateClientSearchFocusRing === 'function') {
                updateClientSearchFocusRing(false);
            }
        }
    };

    const insertQueryBtn = document.getElementById('btnInsertQuery');
    if (insertQueryBtn) {
        insertQueryBtn.addEventListener('click', () => {
            generateInsertQueries();
        });
    }
}

function initDatePicker() {
    const dateInput = document.getElementById('dateRange');
    const fromDateEl = document.getElementById('fromDate');
    const toDateEl = document.getElementById('toDate');

    if (!dateInput || typeof flatpickr === 'undefined') return;

    if (fromDateEl) fromDateEl.value = '';
    if (toDateEl) toDateEl.value = '';
    dateInput.value = '';

    flatpickrInstance = flatpickr(dateInput, {
        mode: "range",
        dateFormat: "Y-m-d",
        maxDate: "today",
        allowInput: false,
        clickOpens: false,
        defaultDate: null,
        locale: {
            rangeSeparator: "  →  ",
            firstDayOfWeek: 1,
            weekdays: {
                shorthand: ["CN", "T2", "T3", "T4", "T5", "T6", "T7"],
                longhand: ["Chủ nhật", "Thứ hai", "Thứ ba", "Thứ tư", "Thứ năm", "Thứ sáu", "Thứ bảy"]
            },
            months: {
                shorthand: ["Th1", "Th2", "Th3", "Th4", "Th5", "Th6", "Th7", "Th8", "Th9", "Th10", "Th11", "Th12"],
                longhand: ["Tháng 1", "Tháng 2", "Tháng 3", "Tháng 4", "Tháng 5", "Tháng 6", "Tháng 7", "Tháng 8", "Tháng 9", "Tháng 10", "Tháng 11", "Tháng 12"]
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

            applyAllFilters(true);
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
            applyAllFilters(true);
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

function initTableDropdown() {
    const input = document.getElementById('table_filter');
    const dropdown = document.getElementById('table-filter-dropdown');
    if (!input || !dropdown) return;

    input.addEventListener('click', (e) => {
        if (input.disabled) return;
        e.stopPropagation();
        toggleTableDropdown();
    });

    input.addEventListener('input', () => {
        selectedTableFilter = input.value.trim();
        const box = input.closest('.input-box');
        if (box) {
            if (input.value && input.value.trim().length > 0) {
                box.classList.add('has-value');
            } else {
                box.classList.remove('has-value');
            }
        }
        applyAllFilters(true);
    });

    document.addEventListener('click', (e) => {
        if (!input.contains(e.target) && !dropdown.contains(e.target)) {
            dropdown.classList.remove('show');
        }
    });
}

function toggleTableDropdown() {
    const input = document.getElementById('table_filter');
    const dropdown = document.getElementById('table-filter-dropdown');
    if (!input || !dropdown || input.disabled) return;

    if (dropdown.classList.contains('show')) {
        dropdown.classList.remove('show');
        return;
    }

    renderTableDropdownItems();
    dropdown.scrollTop = 0;
    dropdown.classList.add('show');
}

function renderTableDropdownItems() {
    const dropdown = document.getElementById('table-filter-dropdown');
    const input = document.getElementById('table_filter');
    if (!dropdown || !input) return;

    dropdown.innerHTML = '';

    const items = ['Tất cả bảng', ...AUDIT_TABLES];
    const orderedItems = typeof window.prioritizeSelectedDropdownItems === 'function'
        ? window.prioritizeSelectedDropdownItems(items, selectedTableFilter)
        : items;

    orderedItems.forEach(tbl => {
        const item = document.createElement('div');
        item.className = 'dropdown-item';
        item.textContent = tbl;
        item.dataset.value = tbl === 'Tất cả bảng' ? '' : tbl;

        const isSelected = (tbl === 'Tất cả bảng' && !selectedTableFilter) || (tbl === selectedTableFilter);
        if (isSelected) {
            item.classList.add('selected');
        }

        item.addEventListener('mousedown', (e) => {
            e.preventDefault();
            selectedTableFilter = item.dataset.value;
            input.value = selectedTableFilter ? selectedTableFilter : '';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            input.dispatchEvent(new Event('change', { bubbles: true }));
            dropdown.classList.remove('show');
            input.blur();
            applyAllFilters(true);
        });

        dropdown.appendChild(item);
    });
}

/**
 * Áp dụng bộ lọc (Bảng + Ngày + Client Search) trên toàn bộ danh sách dữ liệu gốc
 * Sau đó tính toán lại tổng số trang và clamp trang hiện tại
 * @param {boolean} resetPageToOne - true nếu cần đưa về trang 1 khi lọc thay đổi
 */
function applyAllFilters(resetPageToOne = false) {
    const searchInput = document.getElementById('clientSearch');
    const searchTerm = searchInput ? searchInput.value.trim().toLowerCase() : '';

    currentFilteredRecords = allFetchedRecords.filter(row => {
        // row[0]: Table, row[1]: Time ("YYYY-MM-DD HH:MM:SS"), row[2]: client_ip, row[3]: Database, row[4]: Data
        const rowTable = String(row[0] || '').trim();
        const rowTime = String(row[1] || '').trim();

        // 1. Lọc theo Bảng
        if (selectedTableFilter && selectedTableFilter !== 'Tất cả bảng') {
            if (rowTable.toLowerCase() !== selectedTableFilter.toLowerCase()) {
                return false;
            }
        }

        // 2. Lọc theo Khoảng ngày (Date Range)
        if (selectedFromDate && selectedToDate) {
            const startBound = selectedFromDate + ' 00:00:00';
            const endBound = selectedToDate + ' 23:59:59';
            if (rowTime < startBound || rowTime > endBound) {
                return false;
            }
        } else if (selectedFromDate) {
            const startBound = selectedFromDate + ' 00:00:00';
            const endBound = selectedFromDate + ' 23:59:59';
            if (rowTime < startBound || rowTime > endBound) {
                return false;
            }
        }

        // 3. Lọc theo Client Search (toàn bộ các cột trên toàn bộ dữ liệu)
        if (searchTerm) {
            const matches = row.some(cell => String(cell || '').toLowerCase().includes(searchTerm));
            if (!matches) {
                return false;
            }
        }

        return true;
    });

    // rawTableData luôn chứa toàn bộ danh sách đã lọc (phục vụ Xuất Excel & Insert Query toàn bộ)
    rawTableData = currentFilteredRecords;
    rawTableColumns = tableColumns;
    if (typeof filteredTableData !== 'undefined') {
        filteredTableData = currentFilteredRecords;
    }

    // 1. Tính toán lại tổng số trang (total pages)
    totalPages = calculateTotalPages(currentFilteredRecords.length, PAGE_SIZE);

    // 2. Đảm bảo trang hiện tại (current page) không vượt quá tổng số trang mới bằng cách điều chỉnh (clamp)
    if (resetPageToOne) {
        currentPage = 1;
    } else {
        currentPage = clampPage(currentPage, totalPages);
    }

    renderCurrentPage();
}

/**
 * Hiển thị dữ liệu của trang hiện tại và cập nhật khu vực phân trang
 */
function renderCurrentPage() {
    if (!hasFetchedData && allFetchedRecords.length === 0) {
        showStandbyPlaceholder();
        return;
    }
    hideStandbyPlaceholder();

    // Chuyển 1-based currentPage sang 0-based page index tại một nơi duy nhất
    const page0 = toZeroBasedPageIndex(currentPage);
    const startIdx = page0 * PAGE_SIZE;
    const endIdx = startIdx + PAGE_SIZE;
    const pageRows = currentFilteredRecords.slice(startIdx, endIdx);

    displayTable(pageRows, tableColumns);

    const rowCount = document.getElementById('rowCount');
    if (rowCount) {
        rowCount.textContent = currentFilteredRecords.length.toLocaleString();
    }

    const tableFooter = document.querySelector('.table-footer');
    if (tableFooter) {
        if (currentFilteredRecords.length > 0) {
            tableFooter.classList.remove('hidden');
        } else {
            tableFooter.classList.add('hidden');
        }
    }

    const insertBtn = document.getElementById('btnInsertQuery');
    if (insertBtn) {
        insertBtn.disabled = (currentFilteredRecords.length === 0);
    }

    // Render component Pagination shadcn/ui ở chính giữa table-footer
    const paginationNav = document.getElementById('paginationNav');
    if (paginationNav) {
        renderShadcnPagination(paginationNav, currentPage, totalPages, (newPage) => {
            currentPage = clampPage(newPage, totalPages);
            renderCurrentPage();
            const tableScroll = document.querySelector('.table-scroll');
            if (tableScroll) {
                tableScroll.scrollTop = 0;
            }
        });
    }
}

async function fetchDeletedRecordsLog() {
    isFetching = true;
    hasFetchedData = true;
    setFiltersEnabled(false);
    hideStandbyPlaceholder();
    const loadBtn = document.getElementById('btnLoad') || document.getElementById('btnCheckDeletedData');
    const loadIcon = document.getElementById('btnLoadIcon');
    if (loadBtn) {
        loadBtn.disabled = true;
    }
    if (loadIcon) {
        loadIcon.classList.add('btn-load-spin');
    }

    if (typeof showTableLoadingState === 'function') {
        showTableLoadingState('Đang tải danh sách bản ghi PostgreSQL bị xóa...', 5);
    } else if (typeof showTableSkeleton === 'function') {
        showTableSkeleton(5, 5);
    }

    try {
        const response = await fetch('/api/postgres/get-deleted-records-log', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({})
        });

        let data = null;
        try {
            data = await response.json();
        } catch (e) {}

        if (typeof isUnauthorizedResponse === 'function' && isUnauthorizedResponse(response.status, data)) {
            if (typeof showAuthExpiredModal === 'function') {
                showAuthExpiredModal(data ? data.message : null);
            }
            return;
        }

        if (data && Array.isArray(data.result)) {
            allFetchedRecords = data.result.map(row => {
                if (row && row.length >= 5 && row[4]) {
                    try {
                        const parsedData = (typeof row[4] === 'string') ? JSON.parse(row[4]) : row[4];
                        if (parsedData && typeof parsedData === 'object') {
                            if ('feed_records_id' in parsedData) {
                                parsedData.feed_records_id = (typeof formatPgArrayString === 'function')
                                    ? formatPgArrayString(parsedData.feed_records_id)
                                    : (Array.isArray(parsedData.feed_records_id)
                                        ? (parsedData.feed_records_id.length > 0 ? `{${parsedData.feed_records_id.join(',')}}` : '{}')
                                        : String(parsedData.feed_records_id || '{}'));
                            }
                            if ('records_id' in parsedData) {
                                parsedData.records_id = (typeof formatPgArrayString === 'function')
                                    ? formatPgArrayString(parsedData.records_id)
                                    : String(parsedData.records_id || '{}');
                            }
                            row[4] = JSON.stringify(parsedData);
                        }
                    } catch (e) {}
                }
                return row;
            });
            tableColumns = data.columns || ['Table', 'Time', 'client_ip', 'Database', 'Data'];

            applyAllFilters(true);

            if (typeof Toast !== 'undefined' && Toast.success) {
                Toast.success('Thành công', `Đã tải ${allFetchedRecords.length.toLocaleString()} bản ghi PostgreSQL bị xóa`);
            }
        } else {
            allFetchedRecords = [];
            tableColumns = data ? (data.columns || ['Table', 'Time', 'client_ip', 'Database', 'Data']) : ['Table', 'Time', 'client_ip', 'Database', 'Data'];
            applyAllFilters(true);

            if (typeof Toast !== 'undefined' && Toast.warning) {
                Toast.warning('Không có dữ liệu', (data && data.message) ? data.message : 'Chưa có bản ghi PostgreSQL nào bị xóa được ghi nhận.');
            }
        }
    } catch (error) {
        console.error('Error fetching postgres deleted records log:', error);
        if (typeof Toast !== 'undefined' && Toast.error) {
            Toast.error('Lỗi kết nối', 'Không thể kết nối tới máy chủ để đọc file audit log.');
        }
        allFetchedRecords = [];
        applyAllFilters(true);
    } finally {
        isFetching = false;
        setFiltersEnabled(hasLoadedTableResults());
        if (loadBtn) {
            loadBtn.disabled = false;
        }
        if (loadIcon) {
            loadIcon.classList.remove('btn-load-spin');
        }
        document.body.classList.remove('app-loading-state');
    }
}

async function generateInsertQueries() {
    if (!rawTableData || rawTableData.length === 0) {
        if (typeof Toast !== 'undefined' && Toast.warning) {
            Toast.warning('Không có dữ liệu', 'Không có bản ghi nào trên bảng để tạo câu lệnh Insert.');
        }
        return;
    }

    const insertBtn = document.getElementById('btnInsertQuery');
    if (insertBtn) {
        insertBtn.disabled = true;
    }

    if (typeof showLoading === 'function') {
        showLoading();
    }

    try {
        const rowsToSend = rawTableData.map(r => ({
            table: r[0],
            time: r[1],
            client_ip: r[2],
            schema: r[3],
            data: r[4]
        }));

        const res = await fetch('/api/postgres/generate-insert-query', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json'
            },
            body: JSON.stringify({
                rows: rowsToSend
            })
        });

        let result = null;
        try {
            result = await res.json();
        } catch (e) {}

        if (typeof isUnauthorizedResponse === 'function' && isUnauthorizedResponse(res.status, result)) {
            if (typeof showAuthExpiredModal === 'function') {
                showAuthExpiredModal(result ? result.message : null);
            }
            return;
        }

        if (!res.ok || !result || !result.success) {
            const msg = (result && result.message) ? result.message : `Lỗi khi tạo câu lệnh Insert (HTTP ${res.status})`;
            if (typeof Toast !== 'undefined' && Toast.error) {
                Toast.error('Lỗi tạo Insert Query', msg);
            }
            return;
        }

        // Tải file .txt về máy người dùng
        const content = result.content || '';
        const filename = result.filename || `postgres_insert_queries_${new Date().toISOString().slice(0, 10)}.txt`;

        const blob = new Blob([content], { type: 'text/plain;charset=utf-8' });
        const downloadUrl = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = downloadUrl;
        link.download = filename;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        URL.revokeObjectURL(downloadUrl);

        if (typeof Toast !== 'undefined' && Toast.success) {
            Toast.success('Thành công', `Đã xuất file câu lệnh Insert (${result.count || rowsToSend.length} bản ghi)`);
        }
    } catch (err) {
        console.error('Error generating insert queries:', err);
        if (typeof Toast !== 'undefined' && Toast.error) {
            Toast.error('Lỗi hệ thống', err.message || 'Không thể tạo file câu lệnh Insert.');
        }
    } finally {
        if (typeof hideLoading === 'function') {
            hideLoading();
        }
        if (insertBtn) {
            insertBtn.disabled = (rawTableData.length === 0);
        }
    }
}

/**
 * ==============================================================================
 * KVMES AUDIT DAEMON STATUS MONITORING
 * ==============================================================================
 */
async function fetchAuditSlotStatus() {
    const dot = document.getElementById('slotStatusDot');
    const statusText = document.getElementById('slotStatusText');

    if (!statusText || !dot) return;

    try {
        const res = await fetch('/api/postgres/audit-slot-status');
        if (!res.ok) return;
        const data = await res.json();
        if (data.status === 'ok') {
            const isActive = data.active;
            const container = document.getElementById('slotStatusContainer');
            statusText.textContent = 'Native Stream Status';
            if (isActive) {
                dot.style.background = '#22c55e';
                dot.style.boxShadow = '0 0 8px #22c55e';
                statusText.style.color = '#4ade80';
                if (container) container.title = 'Native Stream: Online';
            } else {
                dot.style.background = '#ef4444';
                dot.style.boxShadow = '0 0 8px #ef4444';
                statusText.style.color = '#f87171';
                if (container) container.title = 'Native Stream: Offline';
            }
        }
    } catch (e) {
        console.warn('Error fetching audit slot status:', e);
    }
}

