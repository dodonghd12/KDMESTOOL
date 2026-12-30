/**
 * ==============================================================================
 * KDMES TOOL — Check KD Account Controller
 * Real-time Account & Password Inspector querying kvmes.account & kvmes.user
 * Features:
 * - Masked / Revealed Passwords with Inline Double-Click Editing (Confirm/Cancel)
 * - Granular Role Badge Management with Remove (x) and Add (+) Popover
 * - 3-Second Hold to Save Button with Progress Animation
 * - Full Undo Support & Client Search Filtering
 * ==============================================================================
 */

(function () {
    // ── 1. ROLE DEFINITIONS & MAPPINGS ──────────────────────────────────────────
    const ROLE_DEFINITIONS = [
        { id: 0, name: "Tài khoản chưa được chỉ định" },
        { id: 1, name: "IT" },
        { id: 2, name: "Chủ quản" },
        { id: 3, name: "Sinh quản" },
        { id: 4, name: "Sinh quản điều động TGCP" },
        { id: 5, name: "Nhân viên test keo nhanh" },
        { id: 6, name: "Nhân viên QLCL" },
        { id: 7, name: "Nhân viên thao tác" },
        { id: 8, name: "Nhân viên vận chuyển" },
        { id: 9, name: "Nhân viên IE" },
        { id: 10, name: "Nhân viên khai phá" },
        { id: 11, name: "Nhân viên kiểm tra" },
        { id: 12, name: "Nhân viên Vi tính" }
    ];

    const ALL_ALLOWED_ROLE_IDS = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12];
    const ROLE_MAP = {};
    ROLE_DEFINITIONS.forEach(r => { ROLE_MAP[r.id] = r.name; });

    function getRoleName(id) {
        const num = Number(id);
        return ROLE_MAP[num] !== undefined ? ROLE_MAP[num] : `Quyền ${id}`;
    }

    // ── 2. STATE VARIABLES ──────────────────────────────────────────────────────
    let allAccountRecords = [];
    let currentFilteredRecords = [];
    let searchDebounceTimeout = null;
    let isFetchingAccounts = false;
    let isSavingAccounts = false;
    let lastQueryTerm = '';
    let activeRoleDropdown = null;
    let selectedDepartmentFilter = '';
    let availableDepartments = [];

    // ── STANDBY PLACEHOLDER HELPERS ─────────────────────────────────────────
    function showStandbyPlaceholder() {
        const ph = document.getElementById('tableStandbyPlaceholder');
        const tbl = document.getElementById('checkAccountTable');
        const tbody = document.getElementById('checkAccountTableBody');
        const footer = document.getElementById('checkAccountTableFooter') || document.querySelector('.table-footer');
        const container = document.getElementById('checkAccountTableContainer');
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
            footer.style.setProperty('display', 'none', 'important');
        }
        if (container) {
            container.classList.add('standby-mode');
            container.classList.remove('has-data');
            container.classList.remove('hidden');
            container.style.display = 'flex';
        }
    }

    function hideStandbyPlaceholder() {
        const ph = document.getElementById('tableStandbyPlaceholder');
        const tbl = document.getElementById('checkAccountTable');
        const footer = document.getElementById('checkAccountTableFooter') || document.querySelector('.table-footer');
        const container = document.getElementById('checkAccountTableContainer');
        if (ph) {
            ph.classList.add('has-data');
            ph.style.display = 'none';
        }
        if (tbl) {
            tbl.style.display = '';
        }
        if (footer) {
            footer.classList.remove('hidden');
            footer.style.removeProperty('display');
            footer.style.display = '';
        }
        if (container) {
            container.classList.remove('standby-mode');
            container.classList.add('has-data');
            container.classList.remove('hidden');
            container.style.display = 'flex';
        }
    }

    // ── 3. INITIALIZATION ───────────────────────────────────────────────────────
    document.addEventListener('DOMContentLoaded', () => {
        if (typeof showAbout === 'function') {
            document.addEventListener('sidebar:about', showAbout);
        }

        const accountInp = document.getElementById('accountIdInput');

        if (accountInp) {
            // Live debounced search when user types
            accountInp.addEventListener('input', () => {
                if (searchDebounceTimeout) clearTimeout(searchDebounceTimeout);
                searchDebounceTimeout = setTimeout(() => {
                    const query = accountInp.value.trim();
                    if (query !== lastQueryTerm) {
                        fetchAccountRecords(query, false);
                    }
                }, 280);
            });

            // Instant search on Enter key
            accountInp.addEventListener('keydown', (e) => {
                if (e.key === 'Enter') {
                    e.preventDefault();
                    if (searchDebounceTimeout) clearTimeout(searchDebounceTimeout);
                    fetchAccountRecords(accountInp.value.trim(), true);
                }
            });

            // Focus on load
            setTimeout(() => {
                if (document.activeElement !== accountInp && (!document.activeElement || document.activeElement.tagName === 'BODY')) {
                    accountInp.focus();
                }
            }, 100);
        }

        const btnFetchAll = document.getElementById('btnFetchAllAccounts');
        if (btnFetchAll) {
            btnFetchAll.addEventListener('click', (e) => {
                e.preventDefault();
                fetchAllAccountRecords();
            });
        }

        showStandbyPlaceholder();
        initDepartmentFilterDropdown();
        initCheckAccountClientSearch();
        initSaveHoldButton();
        initUndoButton();
        initGlobalClickCloser();
    });

    // ── 4. API CALL & DATA FETCHING ─────────────────────────────────────────────
    function mapAccountRecord(item) {
        let initialRoles = [];
        if (Array.isArray(item.roles_list)) {
            initialRoles = item.roles_list.map(Number).filter(n => !isNaN(n));
        } else if (typeof item.roles === 'string' && item.roles.startsWith('{')) {
            initialRoles = item.roles.replace(/[{}]/g, '').split(',').map(x => parseInt(x.trim(), 10)).filter(x => !isNaN(x));
        }
        initialRoles.sort((a, b) => a - b);

        const pwd = item.password !== undefined && item.password !== null ? String(item.password) : '-';
        const pwdStatus = item.password_status || (pwd !== '-' ? 'resolved' : 'empty');

        return {
            id: String(item.id || '').trim(),
            department_id: String(item.department_id || '-').trim(),
            originalPassword: pwd,
            originalPasswordStatus: pwdStatus,
            originalRoles: [...initialRoles],
            currentPassword: pwd,
            passwordStatus: pwdStatus,
            passwordHash: String(item.password_hash || ''),
            currentRoles: [...initialRoles],
            isRevealed: false,
            isEditingPassword: false,
            editPasswordValue: pwd,
            passwordModified: false,
            rolesModified: false,
            isDirty: false
        };
    }

    async function fetchAllAccountRecords() {
        if (isFetchingAccounts) return;
        isFetchingAccounts = true;

        const btn = document.getElementById('btnFetchAllAccounts');
        const icon = document.getElementById('btnFetchAllAccountsIcon');
        if (btn) btn.disabled = true;

        const container = document.getElementById('checkAccountTableContainer');
        const tbody = document.getElementById('checkAccountTableBody');
        const rowCount = document.getElementById('rowCount');

        closeRoleDropdown();

        if (typeof showTableLoadingState === 'function') {
            showTableLoadingState('Đang tải toàn bộ tài khoản từ kvmes.account...', 4, 'checkAccountTableBody');
        } else if (tbody) {
            hideStandbyPlaceholder();
            tbody.innerHTML = `
                <tr class="table-loading-row">
                    <td colspan="4" style="text-align: center; padding: 48px 16px; color: var(--color-text-muted);">
                        <span class="material-symbols-outlined account-loading-spin" style="font-size: 36px; width: 36px; height: 36px; line-height: 36px; display: inline-block; margin: 0 auto 12px; color: var(--color-text-accent, #3DD5C0);">progress_activity</span>
                        <div style="font-size: 14px; font-weight: 500;">Đang tải toàn bộ tài khoản từ kvmes.account...</div>
                    </td>
                </tr>
            `;
        }

        try {
            const res = await fetch('/api/account/fetch-all-accounts', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' }
            });

            let data = null;
            try {
                data = await res.json();
            } catch (e) {
                if (typeof isUnauthorizedResponse === 'function' && isUnauthorizedResponse(res.status, null)) {
                    if (typeof showAuthExpiredModal === 'function') showAuthExpiredModal();
                    throw new Error('Phiên đăng nhập đã hết hạn');
                }
                if (!res.ok) throw new Error(`Lỗi máy chủ (${res.status})`);
            }

            if (typeof isUnauthorizedResponse === 'function' && isUnauthorizedResponse(res.status, data)) {
                if (typeof showAuthExpiredModal === 'function') showAuthExpiredModal(data ? data.message : null);
                throw new Error(data ? data.message : 'Unauthorized');
            }

            if (!data || !data.success) {
                throw new Error(data ? data.message : 'Không nhận được dữ liệu từ máy chủ');
            }

            // Map and initialize record objects
            allAccountRecords = (data.result || []).map(mapAccountRecord);

            syncDepartmentFilterOptions();
            checkAndUpdateDirtyState();
            const clientSearchInp = document.getElementById('clientSearch');
            if (allAccountRecords.length > 0) {
                hideStandbyPlaceholder();
                if (clientSearchInp) {
                    clientSearchInp.disabled = false;
                    clientSearchInp.removeAttribute('disabled');
                }
            }
            applyClientFilter();

            if (typeof Toast !== 'undefined') {
                Toast.success('Thành công', `Đã tải toàn bộ ${allAccountRecords.length} tài khoản từ kvmes.account`);
            }
        } catch (err) {
            console.error('Lỗi khi tải toàn bộ tài khoản:', err);
            if (typeof Toast !== 'undefined') {
                Toast.error('Lỗi tra cứu', err.message || 'Không thể kết nối đến máy chủ');
            }
            if (tbody) {
                tbody.innerHTML = `
                    <tr>
                        <td colspan="4" style="text-align: center; padding: 48px 16px; color: #f87171;">
                            <span class="material-symbols-outlined" style="font-size: 36px; opacity: 0.7; display: block; margin-bottom: 8px;">error</span>
                            <div style="font-size: 14px; font-weight: 500;">${typeof escapeHtml === 'function' ? escapeHtml(err.message) : err.message}</div>
                        </td>
                    </tr>
                `;
            }
        } finally {
            isFetchingAccounts = false;
            if (btn) btn.disabled = false;
        }
    }

    async function fetchAccountRecords(query, isManualSubmit = false) {
        if (isFetchingAccounts) return;
        lastQueryTerm = query;

        const container = document.getElementById('checkAccountTableContainer');
        const tbody = document.getElementById('checkAccountTableBody');
        const rowCount = document.getElementById('rowCount');

        // Close any active dropdown
        closeRoleDropdown();

        if (!query) {
            allAccountRecords = [];
            currentFilteredRecords = [];
            syncDepartmentFilterOptions();
            checkAndUpdateDirtyState();
            showStandbyPlaceholder();
            const clientSearchInp = document.getElementById('clientSearch');
            if (clientSearchInp) {
                clientSearchInp.value = '';
                clientSearchInp.disabled = true;
                clientSearchInp.setAttribute('disabled', 'disabled');
                clientSearchInp.closest('.input-wrapper')?.classList.remove('has-value');
            }
            if (tbody) {
                tbody.innerHTML = '';
            }
            if (rowCount) rowCount.textContent = '0';
            return;
        }

        isFetchingAccounts = true;
        if (typeof showTableLoadingState === 'function') {
            showTableLoadingState(`Đang tra cứu tài khoản "${query}"...`, 4, 'checkAccountTableBody');
        } else if (tbody) {
            hideStandbyPlaceholder();
            tbody.innerHTML = `
                <tr class="table-loading-row">
                    <td colspan="4" style="text-align: center; padding: 48px 16px; color: var(--color-text-muted);">
                        <span class="material-symbols-outlined account-loading-spin" style="font-size: 36px; width: 36px; height: 36px; line-height: 36px; display: inline-block; margin: 0 auto 12px; color: var(--color-text-accent, #3DD5C0);">progress_activity</span>
                        <div style="font-size: 14px; font-weight: 500;">Đang tra cứu tài khoản "${escapeHtml(query)}"...</div>
                    </td>
                </tr>
            `;
        }
        if (typeof showLoading === 'function') showLoading();

        try {
            const res = await fetch('/api/account/check-kd-account', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ account_id: query })
            });

            let data = null;
            try {
                data = await res.json();
            } catch (e) {
                if (typeof isUnauthorizedResponse === 'function' && isUnauthorizedResponse(res.status, null)) {
                    if (typeof showAuthExpiredModal === 'function') showAuthExpiredModal();
                    throw new Error('Phiên đăng nhập đã hết hạn');
                }
                if (!res.ok) throw new Error(`Lỗi máy chủ (${res.status})`);
            }

            if (typeof isUnauthorizedResponse === 'function' && isUnauthorizedResponse(res.status, data)) {
                if (typeof showAuthExpiredModal === 'function') showAuthExpiredModal(data ? data.message : null);
                throw new Error(data ? data.message : 'Unauthorized');
            }

            if (!data || !data.success) {
                throw new Error(data ? data.message : 'Không nhận được dữ liệu từ máy chủ');
            }

            // Map and initialize record objects
            allAccountRecords = (data.result || []).map(mapAccountRecord);

            syncDepartmentFilterOptions();
            checkAndUpdateDirtyState();
            const clientSearchInp = document.getElementById('clientSearch');
            if (allAccountRecords.length > 0) {
                hideStandbyPlaceholder();
                if (clientSearchInp) {
                    clientSearchInp.disabled = false;
                    clientSearchInp.removeAttribute('disabled');
                }
            } else {
                if (container) {
                    container.classList.remove('hidden');
                    container.style.display = 'flex';
                }
                if (clientSearchInp) {
                    clientSearchInp.disabled = true;
                    clientSearchInp.setAttribute('disabled', 'disabled');
                }
            }
            applyClientFilter();

            if (isManualSubmit) {
                if (allAccountRecords.length > 0) {
                    Toast.success('Thành công', `Tìm thấy ${allAccountRecords.length} tài khoản khớp với "${query}"`);
                } else {
                    Toast.warning('Không có kết quả', `Không tìm thấy tài khoản nào khớp với "${query}"`);
                }
            }

        } catch (err) {
            console.error('Lỗi khi tra cứu tài khoản:', err);
            allAccountRecords = [];
            currentFilteredRecords = [];
            syncDepartmentFilterOptions();
            Toast.error('Lỗi tra cứu', err.message || 'Không thể kết nối đến máy chủ');
            if (container) {
                container.classList.remove('hidden');
                container.style.display = 'flex';
            }
            const clientSearchInp = document.getElementById('clientSearch');
            if (clientSearchInp) {
                clientSearchInp.disabled = true;
                clientSearchInp.setAttribute('disabled', 'disabled');
            }
            if (tbody) {
                tbody.innerHTML = `
                    <tr>
                        <td colspan="4" style="text-align: center; padding: 48px 16px; color: #f87171;">
                            <span class="material-symbols-outlined" style="font-size: 36px; opacity: 0.7; display: block; margin-bottom: 8px;">error</span>
                            <span>${err.message || 'Lỗi kết nối cơ sở dữ liệu'}</span>
                        </td>
                    </tr>
                `;
            }
            if (rowCount) rowCount.textContent = '0';
        } finally {
            isFetchingAccounts = false;
            if (typeof hideLoading === 'function') hideLoading();
        }
    }

    // ── 5. DEPARTMENT DROPDOWN & CLIENT SEARCH FILTERING ────────────────────────
    function syncDepartmentFilterOptions() {
        const deptSet = new Set();
        allAccountRecords.forEach(r => {
            const dept = String(r.department_id || '-').trim() || '-';
            deptSet.add(dept);
        });

        availableDepartments = Array.from(deptSet).sort((a, b) => {
            if (a === '-' && b !== '-') return 1;
            if (b === '-' && a !== '-') return -1;
            return a.localeCompare(b, 'vi', { sensitivity: 'base' });
        });

        const input = document.getElementById('departmentFilter');
        const dropdown = document.getElementById('department-filter-dropdown');

        if (selectedDepartmentFilter && !availableDepartments.includes(selectedDepartmentFilter)) {
            selectedDepartmentFilter = '';
            if (input) {
                input.value = '';
                input.closest('.input-box')?.classList.remove('has-value');
            }
        }

        const hasRows = allAccountRecords.length > 0;
        if (input) {
            input.disabled = !hasRows;
            if (hasRows) {
                input.removeAttribute('disabled');
            } else {
                input.setAttribute('disabled', '');
                input.value = '';
                input.closest('.input-box')?.classList.remove('has-value');
                selectedDepartmentFilter = '';
                if (dropdown) dropdown.classList.remove('show');
            }
        }
    }

    function selectDepartmentValue(val) {
        const input = document.getElementById('departmentFilter');
        const dropdown = document.getElementById('department-filter-dropdown');
        selectedDepartmentFilter = val || '';
        if (input) {
            input.value = selectedDepartmentFilter;
            const box = input.closest('.input-box');
            if (box) {
                box.classList.toggle('has-value', Boolean(selectedDepartmentFilter));
            }
            input.blur();
        }
        if (dropdown) dropdown.classList.remove('show');
        applyClientFilter();
    }

    function renderDepartmentDropdownItems(filterTerm = '') {
        const dropdown = document.getElementById('department-filter-dropdown');
        const input = document.getElementById('departmentFilter');
        if (!dropdown || !input) return;

        dropdown.innerHTML = '';
        const q = String(filterTerm || '').trim().toLowerCase();
        const items = q
            ? availableDepartments.filter(dept => dept.toLowerCase().includes(q))
            : ['Tất cả bộ phận', ...availableDepartments];

        if (items.length === 0) {
            const emptyItem = document.createElement('div');
            emptyItem.className = 'dropdown-item';
            emptyItem.style.pointerEvents = 'none';
            emptyItem.style.opacity = '0.6';
            emptyItem.textContent = 'Không tìm thấy bộ phận';
            dropdown.appendChild(emptyItem);
            return;
        }

        items.forEach(dept => {
            const item = document.createElement('div');
            item.className = 'dropdown-item';
            item.textContent = dept;
            const val = dept === 'Tất cả bộ phận' ? '' : dept;
            item.dataset.value = val;

            const isSelected = (val === '' && !selectedDepartmentFilter) || (val !== '' && val === selectedDepartmentFilter);
            if (isSelected) {
                item.classList.add('selected');
            }

            item.addEventListener('mousedown', (e) => {
                e.preventDefault();
                selectDepartmentValue(item.dataset.value || '');
            });

            dropdown.appendChild(item);
        });
    }

    function initDepartmentFilterDropdown() {
        const input = document.getElementById('departmentFilter');
        const dropdown = document.getElementById('department-filter-dropdown');
        if (!input || !dropdown) return;

        input.disabled = true;
        input.setAttribute('disabled', '');

        const openDropdown = () => {
            if (input.disabled) return;
            renderDepartmentDropdownItems('');
            dropdown.classList.add('show');
            window.scrollSelectedDropdownItemToTop?.(dropdown);
        };

        input.addEventListener('focus', openDropdown);

        input.addEventListener('click', (e) => {
            if (input.disabled) return;
            e.stopPropagation();
            if (!dropdown.classList.contains('show')) {
                openDropdown();
            }
        });

        input.addEventListener('input', () => {
            if (input.disabled) return;
            const typed = input.value.trim();
            const box = input.closest('.input-box');
            if (box) {
                box.classList.toggle('has-value', Boolean(typed));
            }

            renderDepartmentDropdownItems(typed);
            dropdown.classList.add('show');

            if (!typed) {
                selectedDepartmentFilter = '';
                applyClientFilter();
            } else {
                const exact = availableDepartments.find(d => d.toLowerCase() === typed.toLowerCase());
                if (exact !== undefined) {
                    selectedDepartmentFilter = exact;
                    applyClientFilter();
                }
            }
        });

        input.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' && dropdown.classList.contains('show')) {
                const firstMatch = dropdown.querySelector('.dropdown-item[data-value]');
                if (firstMatch) {
                    e.preventDefault();
                    selectDepartmentValue(firstMatch.dataset.value || '');
                }
            } else if (e.key === 'Escape') {
                dropdown.classList.remove('show');
                input.value = selectedDepartmentFilter;
                input.closest('.input-box')?.classList.toggle('has-value', Boolean(selectedDepartmentFilter));
                input.blur();
            }
        });

        document.addEventListener('click', (e) => {
            if (!input.contains(e.target) && !dropdown.contains(e.target)) {
                dropdown.classList.remove('show');
                if (input.value.trim() !== selectedDepartmentFilter) {
                    input.value = selectedDepartmentFilter;
                    input.closest('.input-box')?.classList.toggle('has-value', Boolean(selectedDepartmentFilter));
                }
            }
        });
    }

    function initCheckAccountClientSearch() {
        const clientSearchInp = document.getElementById('clientSearch');
        if (!clientSearchInp) return;

        clientSearchInp.disabled = true;
        clientSearchInp.setAttribute('disabled', 'disabled');

        clientSearchInp.addEventListener('input', () => {
            applyClientFilter();
        });

        window.customClientSearchHandler = function () {
            applyClientFilter();
        };

        window.updateClientSearchState = function (hasData) {
            if (clientSearchInp) {
                const enable = Boolean(hasData !== undefined ? hasData : (allAccountRecords && allAccountRecords.length > 0));
                clientSearchInp.disabled = !enable;
                if (enable) {
                    clientSearchInp.removeAttribute('disabled');
                } else {
                    clientSearchInp.setAttribute('disabled', 'disabled');
                }
            }
        };
    }

    function applyClientFilter() {
        const clientSearchInp = document.getElementById('clientSearch');
        const term = clientSearchInp ? clientSearchInp.value.trim().toLowerCase() : '';

        let baseRecords = allAccountRecords;
        if (selectedDepartmentFilter) {
            baseRecords = baseRecords.filter(item => {
                const dept = String(item.department_id || '-').trim() || '-';
                return dept === selectedDepartmentFilter;
            });
        }

        if (!term) {
            currentFilteredRecords = [...baseRecords];
        } else {
            currentFilteredRecords = baseRecords.filter(item => {
                const roleNames = item.currentRoles.map(r => getRoleName(r).toLowerCase()).join(' ');
                const isHashed = item.passwordStatus === 'hashed' && !item.passwordModified;
                return (
                    String(item.id || '').toLowerCase().includes(term) ||
                    String(item.currentPassword || '').toLowerCase().includes(term) ||
                    (isHashed && ('sha-256'.includes(term) || 'tùy chỉnh'.includes(term))) ||
                    String(item.department_id || '').toLowerCase().includes(term) ||
                    roleNames.includes(term) ||
                    item.currentRoles.some(r => String(r) === term || `#${r}` === term)
                );
            });
        }

        renderTableBody();
    }

    // ── 6. DIRTY STATE CHECK & FOOTER BUTTON VISIBILITY ──────────────────────────
    function checkAndUpdateDirtyState() {
        let hasAnyDirty = false;

        allAccountRecords.forEach(acc => {
            const pwdChanged = acc.currentPassword !== acc.originalPassword;
            const origSorted = [...acc.originalRoles].sort((a, b) => a - b);
            const currSorted = [...acc.currentRoles].sort((a, b) => a - b);
            const rolesChanged = JSON.stringify(origSorted) !== JSON.stringify(currSorted);

            acc.passwordModified = pwdChanged;
            acc.rolesModified = rolesChanged;
            acc.isDirty = pwdChanged || rolesChanged;

            if (acc.isDirty) {
                hasAnyDirty = true;
            }
        });

        const btnSave = document.getElementById('btnSaveHold');
        const btnUndo = document.getElementById('btnUndoChanges');
        const isHoldBusy = Boolean(btnSave && btnSave.dataset.holdBusy === 'true');
        const disabled = !hasAnyDirty || isSavingAccounts || isHoldBusy;
        if (btnSave) {
            btnSave.style.display = 'inline-flex';
            if (!isHoldBusy) {
                btnSave.disabled = disabled;
            }
        }
        if (btnUndo) {
            btnUndo.style.display = 'inline-flex';
            btnUndo.disabled = disabled;
        }
    }

    // ── 7. RENDER TABLE ROWS ────────────────────────────────────────────────────
    function renderTableBody() {
        const tbody = document.getElementById('checkAccountTableBody');
        const rowCount = document.getElementById('rowCount');
        if (!tbody) return;

        tbody.innerHTML = '';

        if (!currentFilteredRecords.length) {
            const tr = document.createElement('tr');
            tr.innerHTML = `
                <td colspan="4" style="text-align: center; padding: 48px 16px; color: var(--color-text-muted);">
                    <span class="material-symbols-outlined" style="font-size: 36px; opacity: 0.4; display: block; margin-bottom: 8px;">search_off</span>
                    <span>${allAccountRecords.length > 0 ? 'Không tìm thấy kết quả nào khớp với bộ lọc' : 'Không tìm thấy tài khoản nào khớp với từ khóa'}</span>
                </td>
            `;
            tbody.appendChild(tr);
            if (rowCount) rowCount.textContent = '0';
            return;
        }

        currentFilteredRecords.forEach((acc) => {
            const tr = document.createElement('tr');
            if (acc.isDirty) {
                tr.style.background = 'rgba(56, 189, 248, 0.04)';
            }

            // ── Cột 1: Tài Khoản ───────────────────
            const tdAcc = document.createElement('td');
            tdAcc.style.cssText = 'font-weight: 700; color: var(--color-text-primary); font-family: var(--font-family-mono); font-size: 13.5px;';
            tdAcc.textContent = acc.id;
            tr.appendChild(tdAcc);

            // ── Cột 2: Mật Khẩu (Blur / Reveal / Inline Edit) ──
            const tdPwd = document.createElement('td');
            tdPwd.style.cssText = 'font-family: var(--font-family-mono); font-size: 13px; position: relative;';

            if (acc.isEditingPassword) {
                const editWrap = document.createElement('div');
                editWrap.style.cssText = 'display: inline-flex; align-items: center; gap: 6px;';

                const inp = document.createElement('input');
                inp.type = 'text';
                inp.value = acc.editPasswordValue;
                inp.style.cssText = 'width: 120px; height: 28px; padding: 0 8px; font-size: 13px; font-family: var(--font-family-mono); border-radius: 4px; border: 1px solid #38bdf8; background: #0f172a; color: #f8fafc; outline: none; box-shadow: 0 0 8px rgba(56, 189, 248, 0.3);';

                // Nút V (Confirm)
                const btnConfirm = document.createElement('button');
                btnConfirm.type = 'button';
                btnConfirm.title = 'Xác nhận đổi mật khẩu';
                btnConfirm.textContent = '✔';
                btnConfirm.style.cssText = 'width: 26px; height: 26px; display: inline-flex; align-items: center; justify-content: center; border-radius: 4px; border: 1px solid #10b981; background: rgba(16, 185, 129, 0.25); color: #34d399; cursor: pointer; font-size: 13px; font-weight: bold; transition: all 0.15s;';
                btnConfirm.addEventListener('mouseenter', () => { btnConfirm.style.background = '#10b981'; btnConfirm.style.color = '#fff'; });
                btnConfirm.addEventListener('mouseleave', () => { btnConfirm.style.background = 'rgba(16, 185, 129, 0.25)'; btnConfirm.style.color = '#34d399'; });

                // Nút X (Cancel / Undo)
                const btnCancel = document.createElement('button');
                btnCancel.type = 'button';
                btnCancel.title = 'Hủy';
                btnCancel.textContent = '✖';
                btnCancel.style.cssText = 'width: 26px; height: 26px; display: inline-flex; align-items: center; justify-content: center; border-radius: 4px; border: 1px solid #ef4444; background: rgba(239, 68, 68, 0.25); color: #f87171; cursor: pointer; font-size: 13px; font-weight: bold; transition: all 0.15s;';
                btnCancel.addEventListener('mouseenter', () => { btnCancel.style.background = '#ef4444'; btnCancel.style.color = '#fff'; });
                btnCancel.addEventListener('mouseleave', () => { btnCancel.style.background = 'rgba(239, 68, 68, 0.25)'; btnCancel.style.color = '#f87171'; });

                const doConfirm = () => {
                    const val = inp.value.trim();
                    acc.currentPassword = val !== '' ? val : acc.originalPassword;
                    acc.isEditingPassword = false;
                    checkAndUpdateDirtyState();
                    renderTableBody();
                };

                const doCancel = () => {
                    acc.isEditingPassword = false;
                    renderTableBody();
                };

                btnConfirm.addEventListener('click', (e) => { e.stopPropagation(); doConfirm(); });
                btnCancel.addEventListener('click', (e) => { e.stopPropagation(); doCancel(); });

                inp.addEventListener('keydown', (e) => {
                    if (e.key === 'Enter') { e.preventDefault(); doConfirm(); }
                    else if (e.key === 'Escape') { e.preventDefault(); doCancel(); }
                });

                editWrap.appendChild(inp);
                editWrap.appendChild(btnConfirm);
                editWrap.appendChild(btnCancel);
                tdPwd.appendChild(editWrap);

                // Auto-focus input
                setTimeout(() => { inp.focus(); inp.select(); }, 50);

            } else {
                const pwdWrap = document.createElement('div');
                pwdWrap.style.cssText = 'display: inline-flex; align-items: center; gap: 6px;';

                const pwdSpan = document.createElement('span');
                const isHashedUnresolved = acc.passwordStatus === 'hashed' && !acc.passwordModified;
                const isPlain = acc.currentPassword && acc.currentPassword !== '-' && acc.currentPassword !== 'null';
                const displayPwd = isHashedUnresolved
                    ? (acc.isRevealed ? 'SHA-256 (tùy chỉnh)' : '••••••••')
                    : (isPlain ? acc.currentPassword : '-');

                pwdSpan.textContent = displayPwd;

                // Base style with Blur / Revealed transitions
                if (acc.isRevealed) {
                    const revealedColor = acc.passwordModified ? '#fbbf24' : (isHashedUnresolved ? '#f59e0b' : '#38bdf8');
                    const revealedBg = acc.passwordModified ? 'rgba(251, 191, 36, 0.12)' : (isHashedUnresolved ? 'rgba(245, 158, 11, 0.12)' : 'rgba(56, 189, 248, 0.1)');
                    const revealedBorder = acc.passwordModified ? '#fbbf24' : (isHashedUnresolved ? 'rgba(245, 158, 11, 0.35)' : 'rgba(56, 189, 248, 0.3)');
                    pwdSpan.style.cssText = `
                        filter: none;
                        color: ${revealedColor};
                        background: ${revealedBg};
                        border: 1px solid ${revealedBorder};
                        padding: 2px 8px;
                        border-radius: 5px;
                        cursor: pointer;
                        display: inline-block;
                        user-select: text;
                        font-weight: 600;
                        transition: all 0.2s ease;
                    `;
                    pwdSpan.title = isHashedUnresolved
                        ? ('Mật khẩu tùy chỉnh (SHA-256 1 chiều, không thể giải mã ngược)' + (acc.passwordHash ? ' | Hash: ' + acc.passwordHash + '...' : '') + ' | Nhấp đúp hoặc bấm nút sửa để đặt mật khẩu mới')
                        : 'Nhấp 1 lần để làm mờ | Nhấp đúp chuột để sửa mật khẩu';
                } else {
                    pwdSpan.style.cssText = `
                        filter: blur(5px);
                        color: ${acc.passwordModified ? '#fbbf24' : '#94a3b8'};
                        background: rgba(255, 255, 255, 0.05);
                        border: 1px dashed ${acc.passwordModified ? '#fbbf24' : 'rgba(255, 255, 255, 0.12)'};
                        padding: 2px 8px;
                        border-radius: 5px;
                        cursor: pointer;
                        display: inline-block;
                        user-select: none;
                        transition: all 0.2s ease;
                    `;
                    pwdSpan.title = isHashedUnresolved
                        ? 'Mật khẩu tùy chỉnh (SHA-256 1 chiều) — Nhấp 1 lần để xem trạng thái hoặc đổi mật khẩu'
                        : 'Nhấp 1 lần để xem mật khẩu';
                }

                // 1 Click: Toggle blur / reveal
                pwdSpan.addEventListener('click', (e) => {
                    e.stopPropagation();
                    acc.isRevealed = !acc.isRevealed;
                    renderTableBody();
                });

                const triggerEditPassword = () => {
                    const startEdit = () => {
                        acc.isEditingPassword = true;
                        acc.editPasswordValue = acc.currentPassword === '-' ? '' : acc.currentPassword;
                        renderTableBody();
                    };

                    startEdit();
                };

                // Double Click: Enter Edit Mode when revealed
                pwdSpan.addEventListener('dblclick', (e) => {
                    e.stopPropagation();
                    if (acc.isRevealed) {
                        triggerEditPassword();
                    }
                });

                pwdWrap.appendChild(pwdSpan);

                // Quick Edit Icon Button when revealed (Touch-friendly for Mobile)
                if (acc.isRevealed) {
                    const btnQuickEdit = document.createElement('button');
                    btnQuickEdit.type = 'button';
                    btnQuickEdit.className = 'pwd-quick-edit-btn';
                    btnQuickEdit.title = 'Sửa mật khẩu';
                    btnQuickEdit.style.cssText = 'width: 22px; height: 22px; display: inline-flex; align-items: center; justify-content: center; border-radius: 4px; border: 1px solid rgba(56, 189, 248, 0.4); background: rgba(56, 189, 248, 0.15); color: #38bdf8; cursor: pointer; padding: 0; flex-shrink: 0; transition: all 0.15s;';
                    btnQuickEdit.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" style="pointer-events: none;"><path d="M12 20h9"></path><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"></path></svg>';
                    btnQuickEdit.addEventListener('mouseenter', () => {
                        btnQuickEdit.style.background = '#38bdf8';
                        btnQuickEdit.style.color = '#0f172a';
                    });
                    btnQuickEdit.addEventListener('mouseleave', () => {
                        btnQuickEdit.style.background = 'rgba(56, 189, 248, 0.15)';
                        btnQuickEdit.style.color = '#38bdf8';
                    });
                    btnQuickEdit.addEventListener('click', (e) => {
                        e.stopPropagation();
                        triggerEditPassword();
                    });
                    pwdWrap.appendChild(btnQuickEdit);
                }

                tdPwd.appendChild(pwdWrap);
            }
            tr.appendChild(tdPwd);

            // ── Cột 3: Bộ Phận ─────────────────────
            const tdDept = document.createElement('td');
            tdDept.style.cssText = 'text-align: center; color: #34d399; font-weight: 600; font-family: var(--font-family-mono); font-size: 13px;';
            tdDept.textContent = acc.department_id || '-';
            tr.appendChild(tdDept);

            // ── Cột 4: Phân Quyền (Roles Badges with x and +) ──
            const tdRoles = document.createElement('td');
            const roleContainer = document.createElement('div');
            roleContainer.style.cssText = 'display: flex; flex-wrap: wrap; align-items: center; gap: 6px; padding: 4px 0;';

            // 1. Nút + (Add Role) chuyển về ngoài cùng bên trái (cố định vị trí để thao tác tiện lợi)
            const missingRoles = ROLE_DEFINITIONS.filter(r => !acc.currentRoles.includes(r.id));
            if (missingRoles.length > 0) {
                const btnAdd = document.createElement('button');
                btnAdd.type = 'button';
                btnAdd.title = 'Thêm phân quyền cho tài khoản này';
                btnAdd.style.cssText = 'display: inline-flex; align-items: center; justify-content: center; width: 22px; height: 22px; border-radius: 5px; border: 1px dashed rgba(56, 189, 248, 0.5); background: rgba(56, 189, 248, 0.1); color: #38bdf8; cursor: pointer; padding: 0; box-sizing: border-box; flex-shrink: 0; transition: all 0.2s;';
                btnAdd.innerHTML = `<svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" style="display: block; pointer-events: none;"><line x1="12" y1="5" x2="12" y2="19"></line><line x1="5" y1="12" x2="19" y2="12"></line></svg>`;

                btnAdd.addEventListener('mouseenter', () => {
                    btnAdd.style.background = 'rgba(56, 189, 248, 0.25)';
                    btnAdd.style.borderColor = '#38bdf8';
                    btnAdd.style.transform = 'scale(1.08)';
                });
                btnAdd.addEventListener('mouseleave', () => {
                    btnAdd.style.background = 'rgba(56, 189, 248, 0.1)';
                    btnAdd.style.borderColor = 'rgba(56, 189, 248, 0.5)';
                    btnAdd.style.transform = 'scale(1)';
                });

                btnAdd.addEventListener('click', (e) => {
                    e.stopPropagation();
                    showRoleSelectDropdown(btnAdd, acc, missingRoles);
                });

                roleContainer.appendChild(btnAdd);
            }

            // 2. Render từng role badge (nằm bên phải nút +)
            acc.currentRoles.forEach(roleId => {
                const badge = document.createElement('span');
                badge.style.cssText = 'display: inline-flex; align-items: center; gap: 5px; padding: 3px 8px; border-radius: 6px; background: rgba(192, 132, 252, 0.12); color: #c084fc; border: 1px solid rgba(192, 132, 252, 0.3); font-size: 12px; font-weight: 600; line-height: 1.3; transition: all 0.15s;';

                // Nút x nhỏ bên trái (Pixel-perfect centered SVG)
                const btnRemove = document.createElement('span');
                btnRemove.title = `Xóa quyền "${getRoleName(roleId)}"`;
                btnRemove.style.cssText = 'cursor: pointer; display: inline-flex; align-items: center; justify-content: center; width: 16px; height: 16px; border-radius: 50%; background: rgba(239, 68, 68, 0.25); color: #f87171; box-sizing: border-box; flex-shrink: 0; transition: all 0.15s; padding: 0;';
                btnRemove.innerHTML = `<svg width="8" height="8" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round" style="display: block; pointer-events: none;"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg>`;

                btnRemove.addEventListener('mouseenter', () => {
                    btnRemove.style.background = '#ef4444';
                    btnRemove.style.color = '#ffffff';
                    btnRemove.style.transform = 'scale(1.15)';
                });
                btnRemove.addEventListener('mouseleave', () => {
                    btnRemove.style.background = 'rgba(239, 68, 68, 0.25)';
                    btnRemove.style.color = '#f87171';
                    btnRemove.style.transform = 'scale(1)';
                });

                btnRemove.addEventListener('click', (e) => {
                    e.stopPropagation();
                    acc.currentRoles = acc.currentRoles.filter(r => r !== roleId);
                    checkAndUpdateDirtyState();
                    renderTableBody();
                });

                const roleText = document.createElement('span');
                roleText.textContent = `#${roleId} ${getRoleName(roleId)}`;

                badge.appendChild(btnRemove);
                badge.appendChild(roleText);
                roleContainer.appendChild(badge);
            });

            tdRoles.appendChild(roleContainer);
            tr.appendChild(tdRoles);

            // Row click selection
            tr.addEventListener('click', () => {
                tbody.querySelectorAll('tr.selected').forEach(el => el.classList.remove('selected'));
                tr.classList.add('selected');
            });

            tbody.appendChild(tr);
        });

        if (rowCount) {
            rowCount.textContent = currentFilteredRecords.length.toLocaleString();
        }
    }

    // ── 8. ROLE SELECTION POPUP DROPDOWN ─────────────────────────────────────────
    function showRoleSelectDropdown(targetBtn, account, availableRoles) {
        closeRoleDropdown();

        const dropdown = document.createElement('div');
        dropdown.className = 'floating-role-dropdown';
        dropdown.style.cssText = `
            position: absolute;
            z-index: 99999;
            background: #0f172a;
            border: 1px solid rgba(56, 189, 248, 0.3);
            border-radius: 8px;
            box-shadow: 0 10px 25px -5px rgba(0, 0, 0, 0.6), 0 0 15px rgba(56, 189, 248, 0.15);
            max-height: 240px;
            overflow-y: auto;
            min-width: 220px;
            max-width: calc(100vw - 24px);
            padding: 4px;
            backdrop-filter: blur(12px);
        `;

        availableRoles.forEach(r => {
            const item = document.createElement('div');
            item.style.cssText = `
                padding: 6px 10px;
                font-size: 12.5px;
                color: #e2e8f0;
                cursor: pointer;
                border-radius: 5px;
                display: flex;
                align-items: center;
                gap: 8px;
                transition: all 0.15s;
            `;
            item.innerHTML = `
                <span style="color: #38bdf8; font-weight: bold; font-family: var(--font-family-mono); font-size: 11px; background: rgba(56, 189, 248, 0.15); padding: 1px 5px; border-radius: 4px;">#${r.id}</span>
                <span>${escapeHtml(r.name)}</span>
            `;

            item.addEventListener('mouseenter', () => {
                item.style.background = 'rgba(56, 189, 248, 0.18)';
                item.style.color = '#38bdf8';
            });
            item.addEventListener('mouseleave', () => {
                item.style.background = 'transparent';
                item.style.color = '#e2e8f0';
            });

            item.addEventListener('click', (e) => {
                e.stopPropagation();
                if (!account.currentRoles.includes(r.id)) {
                    account.currentRoles.push(r.id);
                }
                checkAndUpdateDirtyState();
                closeRoleDropdown();
                renderTableBody();
            });

            dropdown.appendChild(item);
        });

        document.body.appendChild(dropdown);
        activeRoleDropdown = dropdown;

        // Position dropdown relative to targetBtn with viewport boundary checks
        const rect = targetBtn.getBoundingClientRect();
        const maxDropdownWidth = Math.min(230, window.innerWidth - 20);
        let leftPos = rect.left + window.scrollX;
        if (rect.left + maxDropdownWidth > window.innerWidth - 10) {
            leftPos = Math.max(8, window.innerWidth - maxDropdownWidth - 12 + window.scrollX);
        }
        dropdown.style.left = `${leftPos}px`;

        let topPos = rect.bottom + window.scrollY + 4;
        if (rect.bottom + 250 > window.innerHeight && rect.top > 250) {
            topPos = Math.max(8, rect.top + window.scrollY - 245);
        }
        dropdown.style.top = `${topPos}px`;
    }

    function closeRoleDropdown() {
        if (activeRoleDropdown) {
            if (activeRoleDropdown.parentNode) {
                activeRoleDropdown.parentNode.removeChild(activeRoleDropdown);
            }
            activeRoleDropdown = null;
        }
    }

    function initGlobalClickCloser() {
        document.addEventListener('click', (e) => {
            if (activeRoleDropdown && !activeRoleDropdown.contains(e.target)) {
                closeRoleDropdown();
            }
        });
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && activeRoleDropdown) {
                closeRoleDropdown();
            }
        });
    }

    // ── 9. 3-SECOND HOLD TO SAVE BUTTON CONTROLLER ──────────────────────────────
    function initSaveHoldButton() {
        const btn = document.getElementById('btnSaveHold');
        if (!btn || !window.HoldButton) return;

        window.HoldButton.init(btn, {
            idleLabel: 'Hold to save',
            waitingLabel: 'Keep holding...',
            confirmedLabel: 'Saved',
            theme: 'emerald',
            dialogTitle: 'Xác nhận lưu thay đổi tài khoản?',
            dialogConfirmLabel: 'Save',
            onSettled: () => checkAndUpdateDirtyState()
        });

        btn.addEventListener('holdconfirm', (e) => {
            if (isSavingAccounts) return;
            const promise = executeSaveAccountChanges();
            if (e.detail && typeof e.detail.waitUntil === 'function') {
                e.detail.waitUntil(promise);
            }
        });
    }

    async function executeSaveAccountChanges() {
        if (isSavingAccounts) return;
        const dirtyAccounts = allAccountRecords.filter(acc => acc.isDirty);
        if (!dirtyAccounts.length) return;

        const btnUndo = document.getElementById('btnUndoChanges');
        isSavingAccounts = true;
        if (btnUndo) btnUndo.disabled = true;

        try {
            const payload = {
                updates: dirtyAccounts.map(acc => ({
                    id: acc.id,
                    password: acc.passwordModified ? acc.currentPassword : null,
                    roles: acc.currentRoles
                }))
            };

            const res = await fetch('/api/account/update-kd-accounts', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });

            let data = null;
            try {
                data = await res.json();
            } catch (e) {
                if (!res.ok) throw new Error(`Lỗi máy chủ (${res.status})`);
            }

            if (res.ok && data && data.success) {
                // Update original snapshot
                dirtyAccounts.forEach(acc => {
                    acc.originalPassword = acc.currentPassword;
                    if (acc.passwordModified) {
                        acc.passwordStatus = 'resolved';
                        acc.originalPasswordStatus = 'resolved';
                    }
                    acc.originalRoles = [...acc.currentRoles];
                    acc.isDirty = false;
                    acc.passwordModified = false;
                    acc.rolesModified = false;
                });

                renderTableBody();

                if (typeof Toast !== 'undefined' && Toast.success) {
                    Toast.success('Thành công', data.message || 'Đã lưu thay đổi tài khoản thành công!');
                }
            } else {
                throw new Error((data && data.message) ? data.message : 'Lỗi khi cập nhật cơ sở dữ liệu');
            }
        } catch (err) {
            console.error('Lỗi khi lưu thay đổi:', err);
            if (typeof Toast !== 'undefined' && Toast.error) {
                Toast.error('Lỗi lưu thay đổi', err.message || 'Không thể lưu thay đổi vào cơ sở dữ liệu');
            }
        } finally {
            isSavingAccounts = false;
            checkAndUpdateDirtyState();
        }
    }

    // ── 10. UNDO BUTTON CONTROLLER ──────────────────────────────────────────────
    function initUndoButton() {
        const btnUndo = document.getElementById('btnUndoChanges');
        if (!btnUndo) return;

        btnUndo.addEventListener('click', () => {
            if (btnUndo.disabled || isSavingAccounts) return;
            allAccountRecords.forEach(acc => {
                acc.currentPassword = acc.originalPassword;
                acc.passwordStatus = acc.originalPasswordStatus;
                acc.currentRoles = [...acc.originalRoles];
                acc.isEditingPassword = false;
                acc.passwordModified = false;
                acc.rolesModified = false;
                acc.isDirty = false;
            });

            checkAndUpdateDirtyState();
            renderTableBody();

            if (typeof Toast !== 'undefined' && Toast.info) {
                Toast.info('Đã hoàn tác', 'Đã khôi phục lại tất cả các thay đổi chưa lưu');
            }
        });
    }

    function escapeHtml(str) {
        if (str === null || str === undefined) return '';
        return String(str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#039;');
    }

    window.fetchAccountRecords = fetchAccountRecords;
})();
