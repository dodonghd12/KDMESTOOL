let stations = [];
let currentDepartmentOid = null;
let departmentSearchTimeout = null;
let stationSearchTimeout = null;

// Initialize on page load
document.addEventListener('DOMContentLoaded', async function() {
    if (typeof getDepartments === 'function') {
        departments = await getDepartments();
    }
    initializeCheckScanHistoryByStationEventListeners();
    initDateRangePicker("scan_barcode_history");

    // Initialize: disable station and dateRange on load
    document.getElementById('station').disabled = true;
    document.getElementById('dateRange').disabled = true;
});

function initializeCheckScanHistoryByStationEventListeners() {
    document.addEventListener(
        'contextmenu',
        function (e) {
            const tableContainer = document.querySelector('.scan-history-page .table-container');
            if (!tableContainer) return;

            if (tableContainer.contains(e.target)) {
                e.preventDefault();
                e.stopImmediatePropagation();
                return false;
            }
        },
        true
    );

    // Department search
    const departmentInput = document.getElementById('department'); 
    departmentInput.addEventListener('click', () => {
        departmentInput.value = '';
        departmentInput.closest('.input-box')?.classList.remove('has-value');
        departmentInput.focus();

        const stationInput = document.getElementById('station');
        stationInput.value = '';
        stationInput.disabled = true;
        stationInput.closest('.input-box')?.classList.remove('has-value');
        hideStationDropdown();

        stations = [];
        currentDepartmentOid = null;

        const dateRange = document.getElementById('dateRange');
        if (dateRange) {
            dateRange.disabled = true;
            dateRange.value = '';
            dateRange.closest('.input-box')?.classList.remove('has-value');
        }
        resetDateRange();

        clearTable();
        showDepartmentDropdown(departments);
    });

    departmentInput.addEventListener('input', (e) => {
        const value = e.target.value.trim().toUpperCase();
        clearTimeout(departmentSearchTimeout);

        if (!value) {
            currentDepartmentOid = null;
            stations = [];

            const stationInput = document.getElementById('station');
            stationInput.value = '';
            stationInput.disabled = true;
            stationInput.closest('.input-box')?.classList.remove('has-value');
            hideStationDropdown();

            const dateRange = document.getElementById('dateRange');
            if (dateRange) {
                dateRange.disabled = true;
                dateRange.value = '';
                dateRange.closest('.input-box')?.classList.remove('has-value');
            }
            resetDateRange();

            clearTable();
            showDepartmentDropdown(departments);
            return;
        }
        // Filter and show dropdown immediately
        const keyword = value.toUpperCase();
        const filtered = departments.filter(dept => {
            const id = (dept.id || dept.departmentId || dept.departmentID || '').toUpperCase();
            return id.includes(keyword);
        });
        
        if (filtered.length > 0) {
            showDepartmentDropdown(filtered);
        } else {
            hideDepartmentDropdown();
        }
        
        // Check if value matches a complete department ID (with delay)
        departmentSearchTimeout = setTimeout(() => {
            checkAndLoadStations();
        }, 500);
    });
    
    departmentInput.addEventListener('focus', () => {
        showDepartmentDropdown(departments);
    });
    
    departmentInput.addEventListener('blur', () => {
        setTimeout(() => {
            hideDepartmentDropdown();
            checkAndLoadStations();
        }, 200);
    });
    
    // Station search
    const stationInput = document.getElementById('station');
    stationInput.addEventListener('click', () => {
        // Only show dropdown if station is enabled
        if (!stationInput.disabled) {
            showStationDropdown(stations);
        }
    });
    
    stationInput.addEventListener('input', (e) => {
        if (stationInput.disabled) {
            e.preventDefault();
            return;
        }

        const value = e.target.value.trim();
        clearTimeout(stationSearchTimeout);

        // Always update dropdown immediately when typing
        if (!value) {
            const dateRange = document.getElementById('dateRange');
            if (dateRange) {
                dateRange.disabled = true;
                dateRange.value = '';
                dateRange.closest('.input-box')?.classList.remove('has-value');
            }
            resetDateRange();
            clearTable();
            showStationDropdown(stations);
            return;
        }
        
        // Filter and show dropdown immediately
        const keyword = value.toUpperCase();
        const filtered = stations.filter(station => {
            const id = (station.id || '').toUpperCase();
            const name = (station.name || '').toUpperCase();
            return id.includes(keyword) || name.includes(keyword);
        });
            
        filtered.length
        ? showStationDropdown(filtered)
        : hideStationDropdown();
    });
    
    stationInput.addEventListener('focus', () => {
        if (!stationInput.disabled) {
            showStationDropdown(stations);
        }
    });
    stationInput.addEventListener('blur', () => {
        hideStationDropdown();
    });

    document.getElementById('dateRange')
    ?.addEventListener('input', e => {
        if (!e.target.value) {
            document.getElementById('fromDate').value = '';
            document.getElementById('toDate').value = '';
            checkAndSearchHistoryScanByStation();
        }
    });

}

function showDepartmentDropdown(items) {
    const dropdown = document.getElementById('department-dropdown');
    const deptInput = document.getElementById('department');
    dropdown.innerHTML = '';
    
    if (items.length === 0) {
        dropdown.classList.remove('show');
        return;
    }

    const selectedDept = (deptInput?.value || '').trim() || deptInput?.dataset.lastSelectedValue || currentDepartmentOid || '';
    const orderedItems = typeof window.prioritizeSelectedDropdownItems === 'function'
        ? window.prioritizeSelectedDropdownItems(items, selectedDept, d => d.id || d.departmentId || d.departmentID || '')
        : items;
    
    orderedItems.forEach(dept => {
        const item = document.createElement('div');
        item.className = 'dropdown-item';
        const deptId = dept.id || dept.departmentId || dept.departmentID || '';
        item.textContent = deptId;
        item.dataset.value = deptId;
        if (selectedDept && deptId.toUpperCase() === selectedDept.toUpperCase()) {
            item.classList.add('selected');
        }
        item.addEventListener('mousedown', async (e) => {
            e.preventDefault();
            const input = document.getElementById('department');
            input.value = deptId;
            input.dataset.lastSelectedValue = deptId;
            input.closest('.input-box')?.classList.add('has-value');
            currentDepartmentOid = dept.id;
            hideDepartmentDropdown();
            input.blur();

            const stationInput = document.getElementById('station');
            stationInput.value = '';
            delete stationInput.dataset.lastSelectedValue;
            stationInput.disabled = true;
            stationInput.closest('.input-box')?.classList.remove('has-value');
            hideStationDropdown();

            const dateRange = document.getElementById('dateRange');
            if (dateRange) {
                dateRange.disabled = true;
                dateRange.value = '';
                dateRange.closest('.input-box')?.classList.remove('has-value');
            }
            resetDateRange();
            clearTable();

            // Load stations when department is selected
            await loadStations(currentDepartmentOid);
            stationInput.disabled = false;
        });
        dropdown.appendChild(item);
    });
    
    dropdown.scrollTop = 0;
    dropdown.classList.add('show');
}

function hideDepartmentDropdown() {
    document.getElementById('department-dropdown').classList.remove('show');
}

function handleDepartmentSearch() {
    const keyword = document.getElementById('department').value.trim().toUpperCase();
    
    if (!keyword) {
        // If no keyword, show all departments
        showDepartmentDropdown(departments);
        return;
    }
    
    // Filter departments
    const filtered = departments.filter(dept => {
        const id = (dept.id || dept.departmentId || dept.departmentID || '').toUpperCase();
        return id.includes(keyword);
    });
    
    // Always show dropdown if we have results, even if filtered
    if (filtered.length > 0) {
        showDepartmentDropdown(filtered);
    } else {
        // If no results, still show dropdown but empty (or hide it)
        hideDepartmentDropdown();
    }
}

async function handleDepartmentChange() {
    const departmentValue = document.getElementById('department').value.trim();
    const stationInput = document.getElementById('station');
    const dateRange = document.getElementById('dateRange');

    if (!departmentValue) {
        stationInput.disabled = true;
        stationInput.value = '';
        stationInput.closest('.input-box')?.classList.remove('has-value');
        hideStationDropdown();

        if (dateRange) {
            dateRange.disabled = true;
            dateRange.value = '';
            dateRange.closest('.input-box')?.classList.remove('has-value');
        }
        resetDateRange();
        clearTable();
        stations = [];
        currentDepartmentOid = null;
        return;
    }
    
    // Find department OID - try exact match first
    let dept = departments.find(d => (d.id || d.departmentId || d.departmentID) === departmentValue);
    
    // If not found, try case-insensitive match
    if (!dept) {
        dept = departments.find(d => {
            const id = (d.id || d.departmentId || d.departmentID || '').toUpperCase();
            return id === departmentValue.toUpperCase();
        });
    }
    
    if (!dept) {
        stationInput.disabled = true;
        stationInput.value = '';
        stationInput.closest('.input-box')?.classList.remove('has-value');
        hideStationDropdown();

        if (dateRange) {
            dateRange.disabled = true;
            dateRange.value = '';
            dateRange.closest('.input-box')?.classList.remove('has-value');
        }
        resetDateRange();
        clearTable();
        stations = [];
        currentDepartmentOid = null;
        return;
    }
    
    currentDepartmentOid = dept.id;
    stationInput.value = '';
    stationInput.disabled = true;
    stationInput.closest('.input-box')?.classList.remove('has-value');
    hideStationDropdown();

    if (dateRange) {
        dateRange.disabled = true;
        dateRange.value = '';
        dateRange.closest('.input-box')?.classList.remove('has-value');
    }
    resetDateRange();
    clearTable();

    await loadStations(currentDepartmentOid);
    stationInput.disabled = false;
}

// Check if department value is complete and trigger station load
async function checkAndLoadStations() {
    const departmentValue = document.getElementById('department').value.trim();
    const stationInput = document.getElementById('station');
    const dateRange = document.getElementById('dateRange');

    if (!departmentValue) {
        stationInput.disabled = true;
        stationInput.value = '';
        stationInput.closest('.input-box')?.classList.remove('has-value');
        hideStationDropdown();

        if (dateRange) {
            dateRange.disabled = true;
            dateRange.value = '';
            dateRange.closest('.input-box')?.classList.remove('has-value');
        }
        resetDateRange();
        clearTable();
        stations = [];
        currentDepartmentOid = null;
        return;
    }
    
    // Check if the value matches exactly with a department
    const dept = departments.find(d => {
        const id = (d.id || d.departmentId || d.departmentID || '').toUpperCase();
        return id === departmentValue.toUpperCase();
    });
    
    if (dept) {
        // Found exact match, load stations
        const deptOid = dept.id || dept.departmentId || dept.departmentID;
        if (currentDepartmentOid !== deptOid || stations.length === 0) {
            currentDepartmentOid = deptOid;
            stationInput.value = '';
            stationInput.disabled = true;
            stationInput.closest('.input-box')?.classList.remove('has-value');
            hideStationDropdown();

            if (dateRange) {
                dateRange.disabled = true;
                dateRange.value = '';
                dateRange.closest('.input-box')?.classList.remove('has-value');
            }
            resetDateRange();
            clearTable();

            await loadStations(currentDepartmentOid);
            stationInput.disabled = false;
        }
    } else {
        stationInput.disabled = true;
        stationInput.value = '';
        stationInput.closest('.input-box')?.classList.remove('has-value');
        hideStationDropdown();

        if (dateRange) {
            dateRange.disabled = true;
            dateRange.value = '';
            dateRange.closest('.input-box')?.classList.remove('has-value');
        }
        resetDateRange();
        clearTable();
        stations = [];
        currentDepartmentOid = null;
    }
}

async function loadStations(departmentOid) {
    try {
        const response = await fetch('/api/departments/stations', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({department_oid: departmentOid})
        });

        let data = null;
        try {
            data = await response.json();
        } catch (e) {}

        if (typeof isUnauthorizedResponse === 'function' && isUnauthorizedResponse(response.status, data)) {
            if (typeof showAuthExpiredModal === 'function') {
                showAuthExpiredModal(data ? data.message : null);
            }
            stations = [];
            return;
        }
        stations = (data && data.stations) || [];
    } catch (error) {
        console.error('Error loading stations:', error);
        stations = [];
    }
}

function showStationDropdown(items) {
    const departmentPicked = document.getElementById('department').value.trim();
    const stationPicked = document.getElementById('station').value.trim();
    const fromDatePicked = document.getElementById('fromDate')?.value || '';
    const toDatePicked   = document.getElementById('toDate')?.value || '';

    const stationInput = document.getElementById('station');
    const dropdown = document.getElementById('station-dropdown');
    dropdown.innerHTML = '';
    
    if (items.length === 0) {
        dropdown.classList.remove('show');
        return;
    }

    const selectedStation = (stationInput?.value || '').trim() || stationInput?.dataset.lastSelectedValue || '';
    const orderedItems = typeof window.prioritizeSelectedDropdownItems === 'function'
        ? window.prioritizeSelectedDropdownItems(items, selectedStation, st => st.id || st.ID || st.name || (typeof st === 'string' ? st : ''))
        : items;
    
    orderedItems.forEach(station => {
        const item = document.createElement('div');
        item.className = 'dropdown-item';
        const stationId = station.id || station.ID || station.name || (typeof station === 'string' ? station : '');
        item.textContent = stationId;
        item.dataset.value = stationId;
        if (selectedStation && stationId.toUpperCase() === selectedStation.toUpperCase()) {
            item.classList.add('selected');
        }
        item.addEventListener('mousedown', (e) => {
            e.preventDefault();
            const input = document.getElementById('station');
            input.value = stationId;
            input.dataset.lastSelectedValue = stationId;
            input.closest('.input-box')?.classList.add('has-value');
            const dateRange = document.getElementById('dateRange');
            if (dateRange) {
                dateRange.disabled = false;
            }
            hideStationDropdown();
            input.blur();
            checkAndSearchHistoryScanByStation();
        });
        
        dropdown.appendChild(item);
    });
    
    dropdown.scrollTop = 0;
    dropdown.classList.add('show');
}

function hideStationDropdown() {
    document.getElementById('station-dropdown').classList.remove('show');
}

function checkAndSearchHistoryScanByStation() {
    const department = document.getElementById('department').value.trim();
    const station = document.getElementById('station').value.trim();
    const fromDate = document.getElementById('fromDate')?.value || '';
    const toDate   = document.getElementById('toDate')?.value || '';

    if (!department || !station || !fromDate || !toDate) {
        clearTable();
        return;
    }
    
    SearchHistoryScanByStation(station, fromDate, toDate);
}

async function SearchHistoryScanByStation(station, fromDate, toDate) {
    if (!station) {
        clearTable();
        return;
    }

    const payload = { station };
    
    if (fromDate && toDate) {
        payload.fromDate = fromDate;
        payload.toDate = toDate;
    }

    if (typeof showTableSkeleton === 'function') {
        showTableSkeleton(6, 5);
    }

    try {
        const data = await apiFetch('/api/station/scan-barcode-history', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });

        let dateMsg = '';
        if (fromDate && toDate) {
            dateMsg = fromDate === toDate ? ` trong ${fromDate}` : ` từ ${fromDate} đến ${toDate}`;
        }

        if (!data || !data.result || data.result.length === 0) {
            setTableData([], data ? data.columns : [], null, `Máy ${station} không có lịch sử quét tem${dateMsg}`);
            return;
        }

        setTableData(data.result, data.columns, null, null, `Tìm thấy ${data.result.length} bản ghi lịch sử quét tem`);
    } catch (error) {
        console.error('Error searching scan barcode history:', error);
        clearTable();
    }
}

function formatDate(date) {
    if (!(date instanceof Date)) return '';

    const y = date.getFullYear();
    const m = String(date.getMonth() + 1).padStart(2, '0');
    const d = String(date.getDate()).padStart(2, '0');

    return `${y}-${m}-${d}`;
}

function resetDateRange() {
    const dateRangeEl = document.getElementById('dateRange');
    document.getElementById('fromDate').value = '';
    document.getElementById('toDate').value = '';
    dateRangeEl.value = '';
    dateRangeEl.classList.remove('has-value');
    dateRangeEl.disabled = true;
}