'use strict';

/* ==========================================================================
   Backup Monitor — lógica de la interfaz
   - Sin recargas de página: los datos se refrescan en segundo plano y solo
     se toca el DOM cuando algo cambió, así no se cierran modales ni se
     pierden filas expandidas o selecciones.
   ========================================================================== */

// ---------- fetch con redirección a login en 401 ----------
const nativeFetch = window.fetch.bind(window);
window.fetch = function (input, init) {
    return nativeFetch(input, init).then(function (response) {
        if (response.status === 401) {
            window.location.href = '/login';
            throw new Error('Autenticación requerida');
        }
        return response;
    });
};

// ---------- Utilidades ----------
const $ = function (id) { return document.getElementById(id); };

function esc(value) {
    return String(value === null || value === undefined ? '' : value).replace(/[&<>"']/g, function (c) {
        return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
}

function icon(name, cls) {
    return '<svg class="icon' + (cls ? ' ' + cls : '') + '"><use href="#i-' + name + '"/></svg>';
}

function show(el, visible) {
    if (typeof el === 'string') el = $(el);
    if (el) el.hidden = !visible;
}

function fetchJSON(url, options) {
    return fetch(url, options).then(function (r) { return r.json(); });
}

function postJSON(url, body) {
    return fetchJSON(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body)
    });
}

function errMsg(err) {
    return (err && err.message) ? err.message : String(err);
}

function setBusy(btn, busy, label) {
    if (!btn) return;
    if (busy) {
        if (!btn.dataset.idleHtml) btn.dataset.idleHtml = btn.innerHTML;
        btn.innerHTML = '<span class="spinner"></span><span>' + esc(label || 'Procesando…') + '</span>';
        btn.disabled = true;
        btn.classList.add('is-busy');
    } else {
        if (btn.dataset.idleHtml) {
            btn.innerHTML = btn.dataset.idleHtml;
            delete btn.dataset.idleHtml;
        }
        btn.disabled = false;
        btn.classList.remove('is-busy');
    }
}

function formatNow() {
    const d = new Date();
    const p = function (n) { return String(n).padStart(2, '0'); };
    return p(d.getDate()) + '/' + p(d.getMonth() + 1) + '/' + d.getFullYear() + ' ' +
        p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
}

// ---------- Notificaciones (toasts) ----------
const TOAST_ICONS = { success: 'check-circle', error: 'x-circle', warning: 'alert', info: 'info' };

function showNotification(message, type) {
    type = type || 'info';
    const container = $('toastContainer');
    if (!container) return;

    const el = document.createElement('div');
    el.className = 'toast ' + type;
    el.setAttribute('role', type === 'error' ? 'alert' : 'status');
    el.innerHTML = icon(TOAST_ICONS[type] || 'info') +
        '<div class="toast-msg"></div>' +
        '<button class="toast-close" type="button" aria-label="Cerrar">' + icon('x') + '</button>';
    el.querySelector('.toast-msg').textContent = message;

    const dismiss = function () {
        if (el.classList.contains('is-leaving')) return;
        el.classList.add('is-leaving');
        setTimeout(function () { el.remove(); }, 200);
    };
    el.querySelector('.toast-close').addEventListener('click', dismiss);

    container.appendChild(el);
    while (container.children.length > 4) container.firstElementChild.remove();
    setTimeout(dismiss, type === 'error' ? 8000 : 4500);
}

// ---------- Modales ----------
function openModal(id) {
    const m = $(id);
    if (!m) return;
    m.classList.add('show');
    document.body.classList.add('modal-open');
}

function closeModal(id) {
    const m = $(id);
    if (m) m.classList.remove('show');
    if (!document.querySelector('.modal.show')) document.body.classList.remove('modal-open');
}

function requestCloseModal(id) {
    switch (id) {
        case 'restoreModal': closeRestoreModal(); break;
        case 'targetRestoreModal': closeTargetRestoreModal(); break;
        case 'restoreSummaryModal': closeRestoreSummaryModal(); break;
        case 'configModal': closeConfigModal(); break;
        case 'backupProgressModal': closeBackupProgressModal(); break;
        case 'historyModal': closeHistoryModal(); break;
        case 'filesModal':
            // En un formulario, Escape / clic fuera vuelve a la lista en lugar de cerrar
            if (fbIsEditing()) fbBack();
            else closeFilesModal();
            break;
        case 'confirmModal':
            if (_confirmResolve) _confirmResolve(false);
            break;
    }
}

// Cerrar al hacer clic en el fondo (solo si el clic empezó y terminó en el fondo)
let _overlayDownTarget = null;
document.addEventListener('mousedown', function (e) {
    _overlayDownTarget = (e.target.classList && e.target.classList.contains('modal')) ? e.target : null;
});
document.addEventListener('click', function (e) {
    const t = e.target;
    if (t.classList && t.classList.contains('modal') && t === _overlayDownTarget) {
        requestCloseModal(t.id);
    }
    _overlayDownTarget = null;
});
document.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape') return;
    const open = Array.prototype.slice.call(document.querySelectorAll('.modal.show'));
    if (!open.length) return;
    const top = open.find(function (m) { return m.id === 'confirmModal'; }) || open[open.length - 1];
    requestCloseModal(top.id);
});

// ---------- Diálogo de confirmación ----------
let _confirmResolve = null;

function confirmDialog(opts) {
    const o = Object.assign({
        title: '¿Confirmar acción?',
        message: '',
        html: null,
        confirmText: 'Confirmar',
        variant: 'danger',
        icon: 'alert'
    }, opts || {});

    if (_confirmResolve) _confirmResolve(false);

    $('confirmTitle').textContent = o.title;
    if (o.html !== null) $('confirmMessage').innerHTML = o.html;
    else $('confirmMessage').textContent = o.message;

    const ok = $('confirmOk');
    ok.className = 'btn ' + (o.variant === 'danger' ? 'btn-danger' : 'btn-primary');
    ok.textContent = o.confirmText;

    const ic = $('confirmIcon');
    ic.className = 'modal-icon modal-icon--' + (o.variant === 'danger' ? 'danger' : (o.variant === 'warning' ? 'warning' : 'info'));
    ic.innerHTML = icon(o.icon);

    openModal('confirmModal');
    setTimeout(function () { $('confirmCancel').focus(); }, 30);

    return new Promise(function (resolve) {
        _confirmResolve = function (value) {
            _confirmResolve = null;
            closeModal('confirmModal');
            resolve(value);
        };
    });
}

function detailListHtml(pairs) {
    return '<dl class="detail-list">' + pairs.map(function (p) {
        return '<dt>' + esc(p[0]) + '</dt><dd' + (p[2] ? ' class="mono"' : '') + '>' + esc(p[1]) + '</dd>';
    }).join('') + '</dl>';
}

// ==========================================================================
// Actualización en segundo plano (reemplaza al antiguo location.reload())
// ==========================================================================
const AUTO_REFRESH_MS = 30000;
let _lastRefreshAt = Date.now();
let _nextRefreshAt = Date.now() + AUTO_REFRESH_MS;
let _refreshInFlight = false;
let _liveState = 'ok';

function isUserBusy() {
    return !!document.querySelector('.modal.show') ||
        !!document.querySelector('#backupsContainer input[type="checkbox"]:checked');
}

function setLiveState(state) {
    _liveState = state;
    const el = $('liveIndicator');
    if (!el) return;
    el.classList.toggle('is-syncing', state === 'syncing');
    el.classList.toggle('is-offline', state === 'offline');
    el.classList.toggle('is-paused', state === 'paused');
    updateLastUpdatedLabel();
}

function updateLastUpdatedLabel() {
    const label = $('lastUpdatedLabel');
    if (!label) return;
    if (_liveState === 'offline') { label.textContent = 'Sin conexión con el servidor'; return; }
    if (_liveState === 'syncing') { label.textContent = 'Actualizando…'; return; }
    const s = Math.max(0, Math.round((Date.now() - _lastRefreshAt) / 1000));
    let text;
    if (s < 10) text = 'Actualizado ahora';
    else if (s < 60) text = 'Actualizado hace ' + (Math.floor(s / 5) * 5) + ' s';
    else text = 'Actualizado hace ' + Math.floor(s / 60) + ' min';
    if (_liveState === 'paused') text += ' · en pausa';
    if (label.textContent !== text) label.textContent = text;
}

function refreshData(opts) {
    opts = opts || {};
    const silent = !!opts.silent;
    if (_refreshInFlight) return Promise.resolve();
    _refreshInFlight = true;
    _nextRefreshAt = Date.now() + AUTO_REFRESH_MS;
    setLiveState('syncing');

    const tasks = [refreshStats(), refreshFilesJobIndicator()];
    // En modo silencioso no se re-dibuja la tabla si hay un modal abierto o filas seleccionadas
    if (!silent || !isUserBusy()) tasks.push(loadGroupedBackups(currentPage, { silent: silent }));
    if (opts.includeTargets) tasks.push(loadRestoreTargetsSection());

    return Promise.all(tasks)
        .then(function () {
            _lastRefreshAt = Date.now();
            const full = $('lastUpdateFull');
            if (full) full.textContent = formatNow();
            setLiveState(document.hidden ? 'paused' : 'ok');
        })
        .catch(function (err) {
            setLiveState('offline');
            if (!silent) showNotification('No se pudo actualizar: ' + errMsg(err), 'error');
        })
        .finally(function () { _refreshInFlight = false; });
}

function refreshPage() {
    const btn = $('refreshBtn');
    setBusy(btn, true, 'Actualizando…');
    refreshData({ includeTargets: true }).finally(function () { setBusy(btn, false); });
}

// ---------- KPIs ----------
const STATUS_META = {
    success: { label: 'Exitoso', badge: 'badge-success', icon: 'kpi-icon--success' },
    partial: { label: 'Parcial', badge: 'badge-warning', icon: 'kpi-icon--warning' },
    error: { label: 'Falló', badge: 'badge-danger', icon: 'kpi-icon--danger' }
};
let _lastStatusDetail = null;

function statusDetailText(d) {
    if (!d || !d.total) return '';
    let text = d.ok + ' de ' + d.total + ' bases OK';
    const names = (d.failed_items || []).map(function (i) { return i.name; });
    if (names.length) text += ' · falló ' + names.join(', ');
    return text;
}

function setTextIfChanged(id, value, flash) {
    const el = $(id);
    if (!el) return;
    const v = String(value === null || value === undefined ? '' : value);
    if (el.textContent.trim() === v) return;
    el.textContent = v;
    if (flash) {
        el.classList.remove('is-updated');
        void el.offsetWidth;
        el.classList.add('is-updated');
    }
}

function refreshStats() {
    return fetchJSON('/api/stats').then(function (s) {
        setTextIfChanged('statTotal', s.total, true);
        setTextIfChanged('statLastBackup', s.last_backup, true);
        setTextIfChanged('statTotalSize', s.total_size, true);

        const meta = STATUS_META[s.last_status] || { label: 'Sin datos', badge: '', icon: 'kpi-icon--neutral' };
        const badge = $('statStatus');
        const badgeCls = ('badge badge-lg ' + meta.badge).trim();
        if (badge.className.trim() !== badgeCls) badge.className = badgeCls;
        setTextIfChanged('statStatus', meta.label, false);
        const iconEl = $('statStatusIcon');
        const iconCls = 'kpi-icon ' + meta.icon;
        if (iconEl.className !== iconCls) iconEl.className = iconCls;
        _lastStatusDetail = s.last_status_detail || null;
        setTextIfChanged('statStatusDetail', statusDetailText(_lastStatusDetail), false);
        const tip = (_lastStatusDetail && _lastStatusDetail.failed_items || [])
            .map(function (i) { return i.name + ': ' + i.detail; }).join('\n');
        $('statStatusDetail').title = tip;
    });
}

// ==========================================================================
// Backup manual con progreso en tiempo real
// ==========================================================================
let _backupPollTimer = null;
let _backupPolling = false;
let _backupLineOffset = 0;
let _backupRunning = false;

function setBackupBtnRunning(running) {
    const btn = $('backupBtn');
    if (!btn) return;
    if (running) {
        if (!btn.dataset.idleHtml) btn.dataset.idleHtml = btn.innerHTML;
        btn.innerHTML = '<span class="spinner"></span><span>Backup en curso…</span>';
        btn.classList.add('is-busy');
        btn.title = 'Ver el progreso del backup';
    } else {
        if (btn.dataset.idleHtml) {
            btn.innerHTML = btn.dataset.idleHtml;
            delete btn.dataset.idleHtml;
        }
        btn.classList.remove('is-busy');
        btn.title = '';
    }
}

function resetBackupProgressUI() {
    _backupLineOffset = 0;
    $('backupProgressTitle').textContent = 'Ejecutando backup…';
    $('backupProgressStatus').textContent = 'Iniciando proceso de respaldo…';
    $('backupProgressLog').innerHTML = '<div class="terminal-empty">Esperando salida del proceso…</div>';
    const bar = $('backupProgressBar');
    bar.className = 'progress-bar';
    bar.style.width = '';
    $('backupProgressBarWrap').classList.add('indeterminate');
    const ic = $('backupProgressIcon');
    ic.className = 'modal-icon';
    ic.innerHTML = icon('terminal');
    $('backupProgressDismiss').textContent = 'Continuar en segundo plano';
}

function runBackupNow() {
    // Si ya hay uno corriendo, el botón solo vuelve a mostrar el progreso
    if (_backupRunning) {
        openModal('backupProgressModal');
        return;
    }
    _backupRunning = true;
    setBackupBtnRunning(true);
    resetBackupProgressUI();
    openModal('backupProgressModal');

    fetchJSON('/api/run-backup', { method: 'POST' })
        .then(function (data) {
            if (data.status === 'already_running') {
                $('backupProgressStatus').textContent = 'Ya había un backup en ejecución; mostrando su progreso…';
            }
            startBackupPoll();
        })
        .catch(function (err) {
            finishBackupUI(false, 'No se pudo iniciar el backup: ' + errMsg(err));
        });
}

function startBackupPoll() {
    stopBackupPoll();
    _backupPolling = true;
    pollBackupStatus();
}

function stopBackupPoll() {
    _backupPolling = false;
    if (_backupPollTimer) {
        clearTimeout(_backupPollTimer);
        _backupPollTimer = null;
    }
}

function scheduleBackupPoll() {
    if (_backupPolling) _backupPollTimer = setTimeout(pollBackupStatus, 1200);
}

function classifyLogLine(line) {
    if (line.includes('ERROR') || line.includes('✗') || line.includes('Error') || line.includes('falló')) return 'is-error';
    if (line.includes('✓') || line.includes('completado') || line.includes('exitosamente')) return 'is-success';
    if (line.includes('WARN') || line.includes('Warning')) return 'is-warn';
    return '';
}

function appendBackupLines(lines) {
    if (!lines || !lines.length) return;
    const logEl = $('backupProgressLog');
    const placeholder = logEl.querySelector('.terminal-empty');
    if (placeholder) placeholder.remove();
    const nearBottom = logEl.scrollHeight - logEl.scrollTop - logEl.clientHeight < 40;
    const frag = document.createDocumentFragment();
    lines.forEach(function (line) {
        const div = document.createElement('div');
        div.className = 'terminal-line ' + classifyLogLine(line);
        div.textContent = line;
        frag.appendChild(div);
    });
    logEl.appendChild(frag);
    if (nearBottom) logEl.scrollTop = logEl.scrollHeight;
}

function pollBackupStatus() {
    _backupPollTimer = null;
    fetchJSON('/api/backup-job-status?offset=' + _backupLineOffset)
        .then(function (data) {
            if (!_backupPolling) return;
            appendBackupLines(data.lines);
            if (typeof data.total_lines === 'number') _backupLineOffset = data.total_lines;

            if (data.status === 'running') {
                $('backupProgressStatus').textContent = 'Procesando… ' + _backupLineOffset + ' línea(s) de salida';
                scheduleBackupPoll();
            } else if (data.status === 'success') {
                stopBackupPoll();
                finishBackupUI(true, 'El respaldo finalizó correctamente.');
                showNotification('Backup completado exitosamente', 'success');
                setTimeout(function () { refreshData(); }, 800);
            } else if (data.status === 'error') {
                stopBackupPoll();
                finishBackupUI(false, 'El backup terminó con errores (código: ' + data.return_code + ').');
                showNotification('El backup terminó con errores', 'error');
                setTimeout(function () { refreshData(); }, 800);
            } else {
                // 'idle': el servidor no tiene un trabajo activo (p. ej. se reinició)
                stopBackupPoll();
                _backupRunning = false;
                setBackupBtnRunning(false);
            }
        })
        .catch(function (err) {
            console.warn('Error consultando estado del backup:', err);
            scheduleBackupPoll();
        });
}

function finishBackupUI(success, statusText) {
    _backupRunning = false;
    setBackupBtnRunning(false);
    $('backupProgressBarWrap').classList.remove('indeterminate');
    const bar = $('backupProgressBar');
    bar.style.width = '100%';
    bar.className = 'progress-bar ' + (success ? 'is-success' : 'is-error');
    const ic = $('backupProgressIcon');
    ic.className = 'modal-icon ' + (success ? 'modal-icon--success' : 'modal-icon--danger');
    ic.innerHTML = icon(success ? 'check-circle' : 'x-circle');
    $('backupProgressTitle').textContent = success ? 'Backup completado' : 'El backup falló';
    $('backupProgressStatus').textContent = statusText;
    $('backupProgressDismiss').textContent = 'Cerrar';
}

function closeBackupProgressModal() {
    // El seguimiento continúa en segundo plano; el botón muestra el estado
    closeModal('backupProgressModal');
}

function checkRunningBackup() {
    fetchJSON('/api/backup-job-status?offset=0')
        .then(function (data) {
            if (data.status === 'running' && !_backupRunning) {
                _backupRunning = true;
                setBackupBtnRunning(true);
                resetBackupProgressUI();
                $('backupProgressStatus').textContent = 'Hay un backup en ejecución…';
                startBackupPoll();
            }
        })
        .catch(function () { /* sin bloqueo */ });
}

// ==========================================================================
// Restauración desde una fila de backup
// ==========================================================================
let currentBackupFile = '';
let currentDatabase = '';
let restoreTargets = [];

function fetchRestoreTargets() {
    return fetchJSON('/api/restore-targets').then(function (data) {
        if (data.status !== 'success') throw new Error(data.message || 'No se pudieron cargar los servidores');
        restoreTargets = data.targets || [];
        return restoreTargets;
    });
}

function openRestoreModal(filename, database) {
    currentBackupFile = filename;
    currentDatabase = database;

    $('backupFilename').textContent = filename;
    $('originalDatabase').textContent = database;
    const dbInput = $('targetDatabase');
    dbInput.value = '';
    dbInput.placeholder = 'Ej: ' + database;
    show('targetInfo', false);

    const select = $('targetServer');
    select.innerHTML = '<option value="">Cargando…</option>';
    openModal('restoreModal');

    fetchRestoreTargets()
        .then(function (targets) {
            select.innerHTML = '<option value="">Seleccione un servidor…</option>' +
                targets.map(function (t, i) {
                    return '<option value="' + i + '">' + esc(t.name) + ' — ' + esc(t.host) + '</option>';
                }).join('');
        })
        .catch(function (err) {
            select.innerHTML = '<option value="">Sin servidores disponibles</option>';
            showNotification('Error al cargar destinos: ' + errMsg(err), 'error');
        });
}

function closeRestoreModal() {
    closeModal('restoreModal');
}

function targetDetailsHtml(t) {
    return detailListHtml([
        ['Host', t.host + ':' + t.port, true],
        ['Usuario', t.user, true],
        ['Descripción', t.description || '—']
    ]);
}

function updateTargetInfo() {
    const idx = $('targetServer').value;
    const info = $('targetInfo');
    if (idx !== '' && restoreTargets[idx]) {
        info.innerHTML = targetDetailsHtml(restoreTargets[idx]);
        show(info, true);
    } else {
        show(info, false);
    }
}

async function executeRestore() {
    const targetIndex = $('targetServer').value;
    const dbName = $('targetDatabase').value.trim();

    if (targetIndex === '') {
        showNotification('Debe seleccionar un servidor destino', 'warning');
        return;
    }
    if (!dbName) {
        showNotification('Debe ingresar el nombre de la base de datos destino', 'warning');
        $('targetDatabase').focus();
        return;
    }

    const target = restoreTargets[targetIndex];
    const filename = currentBackupFile;

    const ok = await confirmDialog({
        title: '¿Restaurar este backup?',
        html: detailListHtml([
            ['Servidor', target.name],
            ['Base de datos', dbName, true],
            ['Archivo', filename, true]
        ]) + '<div class="callout callout--danger" style="margin:12px 0 0;">' + icon('alert') +
            '<div>Los datos existentes en la base de datos destino serán sobrescritos.</div></div>',
        confirmText: 'Restaurar',
        icon: 'restore'
    });
    if (!ok) return;

    const btn = $('restoreSubmitBtn');
    setBusy(btn, true, 'Restaurando…');
    showNotification('Restauración en curso, esto puede tardar unos minutos…', 'info');

    postJSON('/api/restore-backup', {
        filename: filename,
        target_index: parseInt(targetIndex, 10),
        database_name: dbName
    })
        .then(function (data) {
            if (data.status === 'success') {
                closeRestoreModal();
                showNotification('Restauración completada exitosamente', 'success');
                showRestoreSummary(data, dbName, target.name, filename);
            } else {
                showNotification('Error en la restauración: ' + data.message, 'error');
            }
        })
        .catch(function (err) { showNotification('Error de conexión: ' + errMsg(err), 'error'); })
        .finally(function () { setBusy(btn, false); });
}

// ==========================================================================
// Resumen de restauración
// ==========================================================================
function showRestoreSummary(data, dbName, serverName, filename) {
    $('restoreSummaryInfo').innerHTML = detailListHtml([
        ['Servidor', serverName || '—'],
        ['Base de datos', dbName, true],
        ['Archivo', filename, true]
    ]);

    const summary = data.table_summary || [];
    const tableEl = $('restoreSummaryTable');

    if (summary.length === 0) {
        tableEl.innerHTML = '<div class="empty-state"><div class="empty-icon">' + icon('table') + '</div>' +
            '<strong>Sin tablas</strong><span>No se encontraron tablas en la base de datos restaurada.</span></div>';
    } else {
        tableEl.innerHTML = '<div class="summary-wrap"><table class="summary-table">' +
            '<thead><tr><th>Tabla</th><th class="col-rows">Registros</th></tr></thead><tbody>' +
            summary.map(function (r) {
                return '<tr><td class="col-name">' + esc(r.table) + '</td>' +
                    '<td class="col-rows">' + (r.rows !== null && r.rows !== undefined ? Number(r.rows).toLocaleString('es') : '?') + '</td></tr>';
            }).join('') +
            '</tbody></table></div>';
    }

    const total = typeof data.total_records === 'number' ? data.total_records.toLocaleString('es') : '?';
    $('restoreSummaryTotal').textContent = summary.length + ' tabla(s) · ' + total + ' registros en total';
    openModal('restoreSummaryModal');
}

function closeRestoreSummaryModal() {
    closeModal('restoreSummaryModal');
}

// ==========================================================================
// Servidores de restauración (tarjetas)
// ==========================================================================
let currentTargetIndex = -1;
let _targetsSig = '';

function loadRestoreTargetsSection() {
    const container = $('targetCardsContainer');
    return fetchRestoreTargets()
        .then(function (targets) {
            const sig = JSON.stringify(targets);
            if (sig === _targetsSig) return;
            _targetsSig = sig;

            if (!targets.length) {
                container.innerHTML = '<div class="empty-state"><div class="empty-icon">' + icon('server') + '</div>' +
                    '<strong>No hay servidores configurados</strong>' +
                    '<span>Agrega destinos en <code>restore_targets.json</code>.</span></div>';
                return;
            }
            container.innerHTML = targets.map(function (t, i) {
                return '<div class="server-card">' +
                    '<div class="server-head">' +
                    '<div class="server-icon">' + icon('server') + '</div>' +
                    '<div style="min-width:0;">' +
                    '<div class="server-name">' + esc(t.name) + '</div>' +
                    '<div class="server-desc">' + esc(t.description || 'Sin descripción') + '</div>' +
                    '</div></div>' +
                    '<dl class="server-meta">' +
                    '<dt>Host</dt><dd>' + esc(t.host) + ':' + esc(t.port) + '</dd>' +
                    '<dt>Usuario</dt><dd>' + esc(t.user) + '</dd>' +
                    '</dl>' +
                    '<button class="btn btn-secondary btn-block" type="button" data-action="target-restore" data-index="' + i + '">' +
                    icon('restore') + '<span>Restaurar base de datos</span></button>' +
                    '</div>';
            }).join('');
        })
        .catch(function (err) {
            _targetsSig = '';
            container.innerHTML = '<div class="empty-state is-error"><div class="empty-icon">' + icon('alert') + '</div>' +
                '<strong>No se pudieron cargar los servidores</strong><span>' + esc(errMsg(err)) + '</span></div>';
        });
}

function openTargetRestoreModal(targetIndex) {
    currentTargetIndex = targetIndex;
    const target = restoreTargets[targetIndex];
    $('targetServerInfo').innerHTML = target
        ? '<div style="font-weight:600;margin-bottom:6px;">' + esc(target.name) + '</div>' + targetDetailsHtml(target)
        : 'Cargando…';

    const select = $('selectBackupFile');
    select.innerHTML = '<option value="">Cargando backups…</option>';
    const dbInput = $('targetDatabaseName');
    dbInput.value = '';
    dbInput.placeholder = 'Ej: mi_base_de_datos';
    $('truncateBeforeRestore').checked = true;
    openModal('targetRestoreModal');

    fetchJSON('/api/backups')
        .then(function (backups) {
            select.innerHTML = '<option value="">Seleccione un archivo de backup…</option>' +
                backups.map(function (b) {
                    const host = b.host ? ' · ' + b.host : '';
                    return '<option value="' + esc(b.filename) + '" data-db="' + esc(b.database) + '">' +
                        esc(b.datetime) + ' — ' + esc(b.database) + ' (' + esc(b.size) + ')' + esc(host) + '</option>';
                }).join('');
        })
        .catch(function (err) {
            select.innerHTML = '<option value="">No se pudieron cargar los backups</option>';
            showNotification('Error al cargar backups: ' + errMsg(err), 'error');
        });
}

function onBackupFileSelected() {
    const opt = $('selectBackupFile').selectedOptions[0];
    const db = opt && opt.dataset.db;
    $('targetDatabaseName').placeholder = db ? 'Ej: ' + db : 'Ej: mi_base_de_datos';
}

function closeTargetRestoreModal() {
    closeModal('targetRestoreModal');
}

async function executeTargetRestore() {
    const backupFile = $('selectBackupFile').value;
    const dbName = $('targetDatabaseName').value.trim();
    const truncate = $('truncateBeforeRestore').checked;
    const target = restoreTargets[currentTargetIndex];

    if (!backupFile) {
        showNotification('Debe seleccionar un archivo de backup', 'warning');
        return;
    }
    if (!dbName) {
        showNotification('Debe ingresar el nombre de la base de datos destino', 'warning');
        $('targetDatabaseName').focus();
        return;
    }

    const warning = truncate
        ? 'La base de datos será <strong>ELIMINADA y RECREADA</strong> antes de restaurar.'
        : 'El backup se cargará sobre la base de datos existente (sin eliminarla).';

    const ok = await confirmDialog({
        title: '¿Restaurar base de datos?',
        html: detailListHtml([
            ['Servidor', target ? target.name : '—'],
            ['Base de datos', dbName, true],
            ['Archivo', backupFile, true]
        ]) + '<div class="callout ' + (truncate ? 'callout--danger' : 'callout--warning') + '" style="margin:12px 0 0;">' +
            icon('alert') + '<div>' + warning + '</div></div>',
        confirmText: 'Restaurar',
        icon: 'restore'
    });
    if (!ok) return;

    const btn = $('targetRestoreSubmitBtn');
    setBusy(btn, true, 'Restaurando…');
    showNotification('Restauración en curso, esto puede tardar unos minutos…', 'info');

    postJSON('/api/restore-backup', {
        filename: backupFile,
        target_index: currentTargetIndex,
        database_name: dbName,
        truncate_before: truncate
    })
        .then(function (data) {
            if (data.status === 'success') {
                closeTargetRestoreModal();
                showNotification('Restauración completada exitosamente', 'success');
                showRestoreSummary(data, dbName, data.server_name || (target && target.name) || '', backupFile);
            } else {
                showNotification('Error en la restauración: ' + data.message, 'error');
            }
        })
        .catch(function (err) { showNotification('Error de conexión: ' + errMsg(err), 'error'); })
        .finally(function () { setBusy(btn, false); });
}

// ==========================================================================
// Configuración de respaldo
// ==========================================================================
let configDatabases = [];
const DB_NAME_RE = /^[a-zA-Z0-9_\-.]+$/;

function openConfigModal() {
    fetchJSON('/api/backup-config')
        .then(function (data) {
            if (data.status !== 'success') {
                showNotification('Error al cargar configuración: ' + data.message, 'error');
                return;
            }
            configDatabases = (data.config.databases || []).slice();
            $('configScheduleTime').value = data.config.schedule_time || '23:30';
            $('newDatabaseInput').value = '';
            renderDatabaseList();

            const srcSelect = $('configSourceServer');
            srcSelect.innerHTML = '<option value="">Usar variable de entorno (DB_HOST)</option>' +
                '<option value="__manual__">Ingresar manualmente…</option>';
            (data.source_servers || []).forEach(function (s, i) {
                const opt = document.createElement('option');
                opt.value = i;
                opt.textContent = s.name + '  (' + s.host + ':' + s.port + ')';
                opt.dataset.info = JSON.stringify({ host: s.host, port: s.port, user: s.user, description: s.description });
                srcSelect.appendChild(opt);
            });

            const savedIdx = data.config.source_db_index;
            const savedManual = data.config.source_manual;
            // La contraseña guardada nunca llega al navegador: el campo queda vacío
            // y, si no se escribe una nueva, el servidor conserva la existente.
            const pwd = $('manualPassword');
            pwd.value = '';
            pwd.placeholder = (savedManual && savedManual.has_password) ? 'Sin cambios' : '••••••';
            show('manualPasswordHint', !!(savedManual && savedManual.has_password));
            if (savedManual) {
                srcSelect.value = '__manual__';
                $('manualHost').value = savedManual.host || '';
                $('manualPort').value = savedManual.port || '3306';
                $('manualUser').value = savedManual.user || '';
            } else {
                srcSelect.value = (savedIdx !== null && savedIdx !== undefined) ? String(savedIdx) : '';
            }
            updateSourceServerInfo();
            openModal('configModal');
        })
        .catch(function (err) { showNotification('Error de conexión: ' + errMsg(err), 'error'); });
}

function updateSourceServerInfo() {
    const srcSelect = $('configSourceServer');
    const infoEl = $('configSourceServerInfo');

    if (srcSelect.value === '__manual__') {
        show(infoEl, false);
        show('configManualHost', true);
        return;
    }
    show('configManualHost', false);

    if (!srcSelect.value) {
        show(infoEl, false);
        return;
    }
    const opt = srcSelect.options[srcSelect.selectedIndex];
    try {
        const s = JSON.parse(opt.dataset.info);
        infoEl.innerHTML = targetDetailsHtml(s);
        show(infoEl, true);
    } catch (e) {
        show(infoEl, false);
    }
}

function closeConfigModal() {
    closeModal('configModal');
}

function renderDatabaseList() {
    const list = $('configDatabaseList');
    if (configDatabases.length === 0) {
        list.innerHTML = '<span class="chip-empty">No hay bases de datos configuradas</span>';
        return;
    }
    list.innerHTML = configDatabases.map(function (db, i) {
        return '<span class="chip">' + icon('database') + esc(db) +
            '<button type="button" data-remove="' + i + '" title="Quitar ' + esc(db) + '" aria-label="Quitar ' + esc(db) + '">' +
            icon('x') + '</button></span>';
    }).join('');
}

function addDatabase() {
    const input = $('newDatabaseInput');
    const name = input.value.trim();
    if (!name) {
        showNotification('Ingrese el nombre de la base de datos', 'warning');
        return;
    }
    if (!DB_NAME_RE.test(name)) {
        showNotification('Nombre inválido: use solo letras, números, guion, guion bajo o punto', 'warning');
        return;
    }
    if (configDatabases.includes(name)) {
        showNotification('La base de datos ya está en la lista', 'warning');
        return;
    }
    configDatabases.push(name);
    input.value = '';
    input.focus();
    renderDatabaseList();
}

function removeDatabase(index) {
    configDatabases.splice(index, 1);
    renderDatabaseList();
}

function saveConfig() {
    const scheduleTime = $('configScheduleTime').value;
    if (!scheduleTime) {
        showNotification('Ingrese la hora de respaldo', 'warning');
        return;
    }
    if (configDatabases.length === 0) {
        showNotification('Agregue al menos una base de datos', 'warning');
        return;
    }

    const srcVal = $('configSourceServer').value;
    let sourceDbIndex = null;
    let sourceManual = null;

    if (srcVal === '__manual__') {
        const host = $('manualHost').value.trim();
        const port = parseInt($('manualPort').value, 10) || 3306;
        const user = $('manualUser').value.trim();
        const password = $('manualPassword').value;
        if (!host) {
            showNotification('Ingrese el host del servidor MySQL', 'warning');
            $('manualHost').focus();
            return;
        }
        // null = mantener la contraseña ya guardada en el servidor
        sourceManual = { host: host, port: port, user: user, password: password ? password : null };
    } else if (srcVal !== '') {
        sourceDbIndex = parseInt(srcVal, 10);
    }

    const saveBtn = $('saveConfigBtn');
    setBusy(saveBtn, true, 'Guardando…');

    postJSON('/api/backup-config', {
        databases: configDatabases,
        schedule_time: scheduleTime,
        source_db_index: sourceDbIndex,
        source_manual: sourceManual
    })
        .then(function (data) {
            if (data.status === 'success') {
                showNotification('Configuración guardada correctamente', 'success');
                closeConfigModal();
            } else {
                showNotification('Error: ' + data.message, 'error');
            }
        })
        .catch(function (err) { showNotification('Error de conexión: ' + errMsg(err), 'error'); })
        .finally(function () { setBusy(saveBtn, false); });
}

// ==========================================================================
// Backup de archivos (tareas entre hosts, manuales o programadas)
// ==========================================================================
const FB_API = '/api/file-backup';
const FB_LOCAL = 'local';
const FB_VIEWS = { tasks: 'fbViewTasks', taskEdit: 'fbViewTaskEdit', run: 'fbViewRun', hosts: 'fbViewHosts', hostEdit: 'fbViewHostEdit' };
const FB_STATUS = {
    running: { label: 'En curso', badge: 'badge-info', toast: 'info' },
    success: { label: 'Completada', badge: 'badge-success', toast: 'success' },
    partial: { label: 'Con errores', badge: 'badge-warning', toast: 'warning' },
    error: { label: 'Fallida', badge: 'badge-danger', toast: 'error' },
    cancelled: { label: 'Cancelada', badge: '', toast: 'warning' }
};
const fb = {
    hosts: [], tasks: [], job: null,
    view: 'tasks', hostReturn: null, runTaskId: null,
    pollTimer: null, lastJobStatus: null, dismissedJob: null
};

function formatBytes(n) {
    if (n === null || n === undefined) return '—';
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    let i = 0;
    n = Number(n);
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    return (i === 0 ? n : n.toFixed(n < 10 ? 2 : 1)) + ' ' + units[i];
}

function formatDateTime(v) {
    if (v === null || v === undefined || v === '') return '—';
    const d = typeof v === 'number' ? new Date(v * 1000) : new Date(v);
    if (isNaN(d)) return '—';
    const p = function (n) { return String(n).padStart(2, '0'); };
    return p(d.getDate()) + '/' + p(d.getMonth() + 1) + '/' + d.getFullYear() + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
}

function formatDuration(secs) {
    secs = Math.round(secs);
    if (secs < 60) return secs + ' s';
    const m = Math.floor(secs / 60);
    if (m < 60) return m + ' min ' + (secs % 60) + ' s';
    return Math.floor(m / 60) + ' h ' + (m % 60) + ' min';
}

// ---------- Variable {fecha_hoy-N} ----------
// {fecha_hoy} = hoy · {fecha_hoy-30} = hoy menos 30 días · {fecha_hoy-30:YYYY-MM-DD} = con formato
const FB_DATE_VAR = /\{\s*fecha_hoy\s*(?:([+-])\s*(\d{1,4})\s*)?(?::([^{}]*))?\}/;

function fbHasDateVar(path) {
    return FB_DATE_VAR.test(path || '');
}

function fbInlineOffset(path) {
    const re = new RegExp(FB_DATE_VAR.source, 'g');
    let m;
    while ((m = re.exec(path || '')) !== null) {
        if (m[2] !== undefined) return (m[1] === '-' ? 1 : -1) * parseInt(m[2], 10);
    }
    return null;
}

function fbFormatDate(d, fmt) {
    const values = {
        YYYY: String(d.getFullYear()).padStart(4, '0'),
        YY: String(d.getFullYear() % 100).padStart(2, '0'),
        MM: String(d.getMonth() + 1).padStart(2, '0'),
        DD: String(d.getDate()).padStart(2, '0')
    };
    return fmt.replace(/YYYY|YY|MM|DD/g, function (t) { return values[t]; });
}

function fbTargetDate(offset) {
    const d = new Date();
    d.setHours(12, 0, 0, 0);
    d.setDate(d.getDate() - offset);
    return d;
}

function fbResolvePath(path, includeOlder) {
    const d = fbTargetDate(fbInlineOffset(path) || 0);
    const resolved = path.replace(new RegExp(FB_DATE_VAR.source, 'g'), function (m, sign, days, fmt) {
        return fbFormatDate(d, (fmt || '').trim() || 'YYYYMMDD');
    });
    return resolved + (includeOlder ? ' (y fechas anteriores)' : '');
}

function fbUpdateDatePanel() {
    const path = $('fbSrcPath').value.trim();
    const has = fbHasDateVar(path);
    show('fbDatePanel', has);
    if (!has) return;
    const offset = fbInlineOffset(path) || 0;
    const d = fbTargetDate(offset);
    $('fbDateExplain').innerHTML = '<span>' + (offset === 0 ? 'Sin días a restar: usa la fecha de hoy'
        : esc('Hoy ' + (offset > 0 ? '−' : '+') + ' ' + Math.abs(offset) + ' día(s)')) + '</span>' +
        '<strong>' + fbFormatDate(d, 'DD/MM/YYYY') + '</strong>' +
        '<span class="muted">· para cambiarlo, edita el número dentro de la ruta</span>';
    $('fbDateResolved').textContent = fbResolvePath(path, $('fbDateOlder').checked);
}

function fbInsertDateVar() {
    const input = $('fbSrcPath');
    const token = '{fecha_hoy-30}';
    const start = input.selectionStart !== null ? input.selectionStart : input.value.length;
    const end = input.selectionEnd !== null ? input.selectionEnd : input.value.length;
    input.value = input.value.slice(0, start) + token + input.value.slice(end);
    input.focus();
    // Deja seleccionado el "30" para escribir directamente los días
    const numStart = start + '{fecha_hoy-'.length;
    input.setSelectionRange(numStart, numStart + 2);
    fbUpdateDatePanel();
}

function fbApi(path, method, body) {
    const opts = { method: method || 'GET' };
    if (body !== undefined) {
        opts.headers = { 'Content-Type': 'application/json' };
        opts.body = JSON.stringify(body);
    }
    return fetch(FB_API + path, opts)
        .then(function (r) { return r.json(); })
        .then(function (d) {
            if (d.status !== 'success') throw new Error(d.message || 'Error inesperado');
            return d;
        });
}

function fbHostById(id) { return fb.hosts.find(function (h) { return h.id === id; }); }

function fbHostName(id) {
    if (id === FB_LOCAL) return 'Local';
    const h = fbHostById(id);
    return h ? h.name : 'host eliminado';
}

function fbHostTitle(id) {
    if (id === FB_LOCAL) return 'Sistema de archivos del contenedor';
    const h = fbHostById(id);
    return h ? h.user + '@' + h.host + ':' + h.port : '';
}

function fbEndpointHtml(ep) {
    return '<span class="fb-ep" title="' + esc(fbHostTitle(ep.host_id)) + '">' +
        icon(ep.host_id === FB_LOCAL ? 'monitor' : 'server', 'icon-sm') +
        '<span class="fb-host">' + esc(fbHostName(ep.host_id)) + '</span>' +
        '<code title="' + esc(ep.path) + '">' + esc(ep.path) + '</code></span>';
}

// ---------- Apertura, vistas y sondeo ----------
function openFilesModal() {
    fb.hostReturn = null;
    fbShowView('tasks');
    openModal('filesModal');
    fbLoadState();
    fbSchedulePoll(1500);
}

function closeFilesModal() {
    closeModal('filesModal');
    fbStopPoll();
    fb.hostReturn = null;
}

function fbIsEditing() {
    return fb.view === 'taskEdit' || fb.view === 'run' || fb.view === 'hostEdit';
}

function fbShowView(view) {
    fb.view = view;
    Object.keys(FB_VIEWS).forEach(function (k) { show(FB_VIEWS[k], k === view); });
    const tab = (view === 'hosts' || view === 'hostEdit') ? 'hosts' : 'tasks';
    document.querySelectorAll('[data-fb-tab]').forEach(function (b) {
        const active = b.dataset.fbTab === tab;
        b.classList.toggle('is-active', active);
        b.setAttribute('aria-selected', String(active));
    });
    fbRenderFooter();
    fbRenderJob(fb.job);
}

function fbBack() {
    if (fb.view === 'hostEdit') {
        const ret = fb.hostReturn;
        fb.hostReturn = null;
        fbShowView(ret ? 'taskEdit' : 'hosts');
    } else {
        fbShowView('tasks');
    }
}

function fbRenderFooter() {
    const f = $('fbFooter');
    const back = function (label) {
        return '<button class="btn btn-secondary" type="button" onclick="fbBack()">' + (label || 'Cancelar') + '</button>';
    };
    switch (fb.view) {
        case 'taskEdit':
            f.innerHTML = back() + '<button id="fbSaveTaskBtn" class="btn btn-primary" type="button" onclick="fbSaveTask()">' +
                icon('save') + '<span>Guardar tarea</span></button>';
            break;
        case 'run':
            f.innerHTML = back('Volver') + '<button id="fbRunBtn" class="btn btn-primary" type="button" onclick="fbExecuteRun()" disabled>' +
                icon('play') + '<span>Ejecutar</span></button>';
            break;
        case 'hostEdit':
            f.innerHTML = '<button id="fbTestHostBtn" class="btn btn-secondary" type="button" style="margin-right:auto" onclick="fbTestHostForm()">' +
                icon('zap') + '<span>Probar conexión</span></button>' + back() +
                '<button id="fbSaveHostBtn" class="btn btn-primary" type="button" onclick="fbSaveHost()">' +
                icon('save') + '<span>Guardar host</span></button>';
            break;
        default:
            f.innerHTML = '<button class="btn btn-secondary" type="button" onclick="closeFilesModal()">Cerrar</button>';
    }
}

function fbLoadState() {
    return fbApi('/state')
        .then(function (d) {
            fb.hosts = d.hosts || [];
            fb.tasks = d.tasks || [];
            $('fbTasksCount').textContent = fb.tasks.length;
            $('fbHostsCount').textContent = fb.hosts.length;
            $('fbDataDir').textContent = d.data_dir;
            show('fbPersistWarn', !d.data_dir_persistent);
            fbPopulateHostSelects();
            fbRenderTasks();
            fbRenderHosts();
            fbRenderJob(d.job);
        })
        .catch(function (err) { showNotification('Error al cargar el backup de archivos: ' + errMsg(err), 'error'); });
}

function fbSchedulePoll(delay) {
    fbStopPoll();
    fb.pollTimer = setTimeout(fbPoll, delay);
}

function fbStopPoll() {
    if (fb.pollTimer) {
        clearTimeout(fb.pollTimer);
        fb.pollTimer = null;
    }
}

function fbPoll() {
    fb.pollTimer = null;
    if (!$('filesModal').classList.contains('show')) return;
    fbApi('/job')
        .then(function (d) { fbRenderJob(d.job); })
        .catch(function () { /* reintenta en el siguiente ciclo */ })
        .finally(function () {
            if ($('filesModal').classList.contains('show')) {
                fbSchedulePoll(fb.job && fb.job.status === 'running' ? 1500 : 8000);
            }
        });
}

// ---------- Progreso de la ejecución ----------
function fbRenderJob(job) {
    const prev = fb.lastJobStatus;
    fb.job = job || null;
    fb.lastJobStatus = job ? job.status : null;

    if (job && prev !== null && prev !== job.status) {
        fbRenderTasks();
        if (prev === 'running' && job.status !== 'running') {
            const st = FB_STATUS[job.status] || { label: job.status, toast: 'info' };
            showNotification('«' + job.task_name + '»: ' + st.label.toLowerCase() + (job.message ? ' · ' + job.message : ''), st.toast);
            fbLoadState();
        }
    }
    updateFilesBtnIndicator(!!job && job.status === 'running');

    const visible = !!job && job.status !== 'idle' && job.started_at !== fb.dismissedJob && fb.view === 'tasks';
    show('fbJobPanel', visible);
    if (!visible) return;

    const running = job.status === 'running';
    const st = FB_STATUS[job.status] || { label: job.status, badge: '' };
    $('fbJobTitle').textContent = job.task_name;
    $('fbJobSub').textContent = (job.trigger === 'scheduled' ? 'Programada' : 'Manual') + ' · modo ' +
        (job.mode === 'move' ? 'mover' : 'copiar') + ' · inicio ' + formatDateTime(job.started_at) +
        (job.finished_at ? ' · fin ' + formatDateTime(job.finished_at) : '');
    const badge = $('fbJobBadge');
    badge.className = 'badge ' + st.badge;
    badge.textContent = st.label;
    show('fbJobCancel', running);
    show('fbJobDismiss', !running);
    show('fbJobHistory', !running && !!job.run_id);

    const pct = job.bytes_total > 0 ? Math.min(100, job.bytes_done / job.bytes_total * 100)
        : (job.items_total ? job.items_done / job.items_total * 100 : 0);
    const bar = $('fbJobBar');
    bar.style.width = (job.status === 'success' ? 100 : pct) + '%';
    bar.className = 'progress-bar progress-bar--rose' +
        (job.status === 'success' ? ' is-success' : (job.status === 'error' || job.status === 'partial' ? ' is-error' : ''));
    $('fbJobProgress').classList.toggle('indeterminate', running && !job.items_total);

    $('fbJobCounts').textContent = job.items_done + '/' + job.items_total + ' elemento(s) · ' +
        job.files_done + '/' + job.files_total + ' archivo(s) · ' + formatBytes(job.bytes_done) + ' de ' + formatBytes(job.bytes_total);
    const end = job.finished_at ? new Date(job.finished_at) : new Date();
    const secs = Math.max(1, (end - new Date(job.started_at)) / 1000);
    $('fbJobSpeed').textContent = (job.bytes_done > 0 ? formatBytes(job.bytes_done / secs) + '/s · ' : '') + formatDuration(secs);
    const current = running && job.current_item
        ? job.current_item + (job.current_file && job.current_file !== job.current_item ? '  ›  ' + job.current_file : '')
        : '';
    $('fbJobCurrent').textContent = current;
    show('fbJobCurrent', !!current);

    const log = $('fbJobLog');
    const nearBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
    const levelClass = { ok: 'is-success', error: 'is-error', warn: 'is-warn' };
    log.innerHTML = (job.log || []).map(function (l) {
        return '<div class="terminal-line ' + (levelClass[l.level] || '') + '">' + esc(l.t + '  ' + l.msg) + '</div>';
    }).join('') || '<div class="terminal-empty">Sin actividad todavía…</div>';
    if (nearBottom) log.scrollTop = log.scrollHeight;
}

function fbCancelJob() {
    fbApi('/job/cancel', 'POST', {})
        .then(function () { showNotification('Cancelando la tarea…', 'info'); fbSchedulePoll(300); })
        .catch(function (err) { showNotification(errMsg(err), 'error'); });
}

function fbOpenJobHistory() {
    if (fb.job && fb.job.run_id) openHistoryModal({ select: fb.job.run_id });
}

function fbDismissJob() {
    if (fb.job) fb.dismissedJob = fb.job.started_at;
    show('fbJobPanel', false);
}

function updateFilesBtnIndicator(running) {
    const btn = $('filesBtn');
    if (!btn) return;
    const dot = btn.querySelector('.activity-dot');
    if (dot) dot.hidden = !running;
    btn.title = running ? 'Hay una tarea de backup de archivos en ejecución' : '';
}

function refreshFilesJobIndicator() {
    // Con el modal abierto el sondeo propio ya lo mantiene al día
    if ($('filesModal').classList.contains('show')) return Promise.resolve();
    return fetchJSON(FB_API + '/job')
        .then(function (d) { if (d.status === 'success') updateFilesBtnIndicator(d.job.status === 'running'); })
        .catch(function () { /* no bloquea el resto del refresco */ });
}

// ---------- Lista de tareas ----------
function fbRenderTasks() {
    const list = $('fbTaskList');
    if (!list) return;
    if (!fb.tasks.length) {
        list.innerHTML = '<div class="empty-state"><div class="empty-icon">' + icon('copy') + '</div>' +
            '<strong>Aún no hay tareas</strong>' +
            '<span>Crea una tarea para copiar o mover archivos entre hosts, por ejemplo grabaciones hacia una unidad de red.</span></div>';
        return;
    }
    const runningId = fb.job && fb.job.status === 'running' ? fb.job.task_id : null;
    list.innerHTML = fb.tasks.map(function (t) {
        const sched = t.schedule && t.schedule.enabled;
        const lr = t.last_run;
        let last = '<span>Sin ejecuciones todavía</span>';
        if (lr) {
            const st = FB_STATUS[lr.status] || { label: lr.status, badge: '' };
            const detail = (lr.files_copied || 0) + (t.mode === 'move' ? ' movido(s)' : ' copiado(s)') +
                (lr.files_skipped ? ', ' + lr.files_skipped + ' sin cambios' : '') +
                ' · ' + formatBytes(lr.bytes);
            const tip = [lr.message].concat(lr.errors || []).filter(Boolean).join('\n');
            const badge = '<span class="badge ' + st.badge + '" title="' + esc(tip) + '">' + st.label + '</span>';
            last = (lr.run_id
                ? '<button type="button" class="badge-btn" data-fb-action="history" data-run="' + esc(lr.run_id) + '" title="Ver el log en el historial">' + badge + '</button>'
                : badge) +
                '<span>' + formatDateTime(lr.finished_at || lr.started_at) + ' · ' + detail + '</span>';
        }
        const next = t.next_run ? '<span>' + icon('clock', 'icon-xs') + 'Próxima: ' + formatDateTime(t.next_run) + '</span>' : '';
        return '<div class="fb-task' + (t.id === runningId ? ' is-running' : '') + '">' +
            '<div class="fb-task-main">' +
            '<div class="fb-task-title"><strong>' + esc(t.name) + '</strong>' +
            '<span class="badge no-dot ' + (t.mode === 'move' ? 'badge-warning' : 'badge-primary') + '">' + (t.mode === 'move' ? 'Mover' : 'Copiar') + '</span>' +
            '<span class="badge no-dot ' + (sched ? 'badge-info' : '') + '">' + icon('clock', 'icon-xs') + (sched ? 'Diario ' + esc(t.schedule.time) : 'Manual') + '</span>' +
            (t.min_age_hours > 0 ? '<span class="badge no-dot" title="Antigüedad mínima">≥ ' + esc(t.min_age_hours) + ' h</span>' : '') +
            (t.source_resolved ? '<span class="badge no-dot badge-primary" title="Fecha calculada en cada ejecución">' +
                icon('calendar', 'icon-xs') + (t.date_offset_effective ? 'Hoy ' + (t.date_offset_effective > 0 ? '−' : '+') + ' ' +
                Math.abs(t.date_offset_effective) + ' d' : 'Fecha de hoy') + (t.date_include_older ? ' y anteriores' : '') + '</span>' : '') +
            (t.id === runningId ? '<span class="badge badge-info">En curso</span>' : '') +
            '</div>' +
            '<div class="fb-route">' + fbEndpointHtml(t.source) + icon('arrow-right', 'route-arrow') + fbEndpointHtml(t.destination) + '</div>' +
            (t.source_resolved ? '<div class="fb-resolved">Hoy procesa: <code>' + esc(t.source_resolved) + '</code></div>' : '') +
            '<div class="fb-task-meta">' + last + next + '</div>' +
            '</div>' +
            '<div class="fb-task-actions">' +
            '<button class="btn btn-secondary btn-sm" type="button" data-fb-action="run" data-id="' + esc(t.id) + '"' + (runningId ? ' disabled' : '') + '>' +
            icon('play') + '<span>Ejecutar</span></button>' +
            '<button class="icon-btn icon-btn-sm primary" type="button" data-fb-action="edit" data-id="' + esc(t.id) + '" title="Editar" aria-label="Editar">' + icon('edit') + '</button>' +
            '<button class="icon-btn icon-btn-sm danger" type="button" data-fb-action="delete" data-id="' + esc(t.id) + '" title="Eliminar" aria-label="Eliminar"' +
            (t.id === runningId ? ' disabled' : '') + '>' + icon('trash') + '</button>' +
            '</div></div>';
    }).join('');
}

async function fbDeleteTask(id) {
    const t = fb.tasks.find(function (x) { return x.id === id; });
    if (!t) return;
    const ok = await confirmDialog({
        title: '¿Eliminar la tarea «' + t.name + '»?',
        message: 'Se elimina solo la configuración de la tarea; los archivos ya copiados o movidos no se modifican.',
        confirmText: 'Eliminar',
        icon: 'trash'
    });
    if (!ok) return;
    fbApi('/tasks/' + encodeURIComponent(id), 'DELETE')
        .then(function () { showNotification('Tarea eliminada', 'success'); fbLoadState(); })
        .catch(function (err) { showNotification(errMsg(err), 'error'); });
}

// ---------- Editor de tareas ----------
function fbPopulateHostSelects() {
    ['fbSrcHost', 'fbDstHost'].forEach(function (id) {
        const sel = $(id);
        const cur = sel.value && sel.value !== '__new__' ? sel.value : (sel.dataset.prev || FB_LOCAL);
        sel.innerHTML = '<option value="local">Local (contenedor)</option>' +
            fb.hosts.map(function (h) {
                return '<option value="' + esc(h.id) + '">' + esc(h.name) + ' — ' + esc(h.user) + '@' + esc(h.host) + '</option>';
            }).join('') +
            '<option value="__new__">+ Agregar host…</option>';
        fbSetSelect(id, cur);
    });
}

function fbSetSelect(id, value) {
    const sel = $(id);
    sel.value = value;
    if (sel.value !== value) sel.value = FB_LOCAL;
    sel.dataset.prev = sel.value;
}

function fbOnHostSelectChange(sel) {
    if (sel.value === '__new__') {
        sel.value = sel.dataset.prev || FB_LOCAL;
        fb.hostReturn = sel.id;
        fbNewHost();
    } else {
        sel.dataset.prev = sel.value;
    }
}

function fbFillTaskForm(t) {
    fbPopulateHostSelects();
    $('fbTaskId').value = t ? t.id : '';
    $('fbTaskName').value = t ? t.name : '';
    fbSetSelect('fbSrcHost', t ? t.source.host_id : FB_LOCAL);
    fbSetSelect('fbDstHost', t ? t.destination.host_id : FB_LOCAL);
    let srcPath = t ? t.source.path : '';
    if (t && t.date_offset_days > 0 && fbHasDateVar(srcPath) && fbInlineOffset(srcPath) === null) {
        srcPath = srcPath.replace(/\{\s*fecha_hoy\s*/g, '{fecha_hoy-' + t.date_offset_days);
    }
    $('fbSrcPath').value = srcPath;
    $('fbDstPath').value = t ? t.destination.path : '';
    document.querySelector('input[name="fbMode"][value="' + (t ? t.mode : 'copy') + '"]').checked = true;
    $('fbSchedEnabled').checked = !!(t && t.schedule && t.schedule.enabled);
    $('fbSchedTime').value = (t && t.schedule && t.schedule.time) || '02:00';
    $('fbMinAge').value = t ? (t.min_age_hours || 0) : 0;
    $('fbDateOlder').checked = !!(t && t.date_include_older);
    fbUpdateDatePanel();
    show('fbEditPreview', false);
    $('fbEditPreviewInfo').textContent = '';
}

function fbNewTask() {
    fbFillTaskForm(null);
    fbShowView('taskEdit');
    $('fbTaskName').focus();
}

function fbEditTask(id) {
    const t = fb.tasks.find(function (x) { return x.id === id; });
    if (!t) return;
    fbFillTaskForm(t);
    fbShowView('taskEdit');
}

function fbCollectTask() {
    return {
        id: $('fbTaskId').value || undefined,
        name: $('fbTaskName').value.trim(),
        source: { host_id: $('fbSrcHost').value, path: $('fbSrcPath').value.trim() },
        destination: { host_id: $('fbDstHost').value, path: $('fbDstPath').value.trim() },
        mode: document.querySelector('input[name="fbMode"]:checked').value,
        min_age_hours: parseFloat($('fbMinAge').value) || 0,
        date_offset_days: 0,   // los días van en la propia variable: {fecha_hoy-30}
        date_include_older: $('fbDateOlder').checked,
        schedule: { enabled: $('fbSchedEnabled').checked, time: $('fbSchedTime').value || '02:00' }
    };
}

function fbSaveTask() {
    const task = fbCollectTask();
    const missing = !task.name ? ['fbTaskName', 'Ingresa un nombre para la tarea']
        : !task.source.path ? ['fbSrcPath', 'Indica la ruta de origen']
        : !task.destination.path ? ['fbDstPath', 'Indica la carpeta de destino'] : null;
    if (missing) {
        showNotification(missing[1], 'warning');
        $(missing[0]).focus();
        return;
    }
    const btn = $('fbSaveTaskBtn');
    setBusy(btn, true, 'Guardando…');
    fbApi('/tasks', 'POST', task)
        .then(function () {
            showNotification(task.id ? 'Tarea actualizada' : 'Tarea creada', 'success');
            return fbLoadState().then(function () { fbShowView('tasks'); });
        })
        .catch(function (err) { showNotification(errMsg(err), 'error'); })
        .finally(function () { setBusy(btn, false); });
}

function fbItemsSummary(d) {
    const eligible = d.items.filter(function (i) { return i.eligible; });
    const bytes = eligible.reduce(function (s, i) { return s + (i.size || 0); }, 0);
    let txt = d.total + ' elemento(s)';
    if (eligible.length !== d.items.length) txt += ' · ' + eligible.length + ' cumplen la antigüedad mínima';
    txt += ' · ' + formatBytes(bytes);
    if (d.truncated) txt += ' · se muestran los primeros ' + d.items.length;
    return txt;
}

function fbRenderItems(container, items, selectable) {
    if (!items.length) {
        container.innerHTML = '<div class="empty-state" style="padding:24px 16px;"><div class="empty-icon">' + icon('folder') + '</div>' +
            '<span>No se encontraron elementos con ese patrón.</span></div>';
        return;
    }
    container.innerHTML = items.map(function (i) {
        const tag = selectable ? 'label' : 'div';
        return '<' + tag + ' class="list-item' + (i.eligible ? '' : ' is-dim') + '">' +
            (selectable ? '<input type="checkbox" class="fb-run-cb" value="' + esc(i.path) + '"' + (i.eligible ? ' checked' : '') + '>' : '') +
            icon(i.is_dir ? 'folder' : 'file', i.is_dir ? '' : 'is-file') +
            '<span class="list-item-name" title="' + esc(i.path) + '">' + esc(i.name) + '</span>' +
            (i.eligible ? '' : '<span class="badge badge-warning no-dot" title="Modificado dentro de la antigüedad mínima">Reciente</span>') +
            '<span class="list-item-size">' + (i.size === null ? '—' : formatBytes(i.size)) + '</span>' +
            '<span class="list-item-date">' + formatDateTime(i.mtime) + '</span>' +
            '</' + tag + '>';
    }).join('');
}

function fbPreviewEditor() {
    const t = fbCollectTask();
    if (!t.source.path) {
        showNotification('Indica la ruta de origen', 'warning');
        $('fbSrcPath').focus();
        return;
    }
    const btn = $('fbEditPreviewBtn');
    setBusy(btn, true, 'Buscando…');
    $('fbEditPreviewInfo').textContent = '';
    fbApi('/preview', 'POST', {
        source: t.source, min_age_hours: t.min_age_hours,
        date_offset_days: t.date_offset_days, date_include_older: t.date_include_older
    })
        .then(function (d) {
            fbRenderItems($('fbEditPreview'), d.items, false);
            show('fbEditPreview', true);
            $('fbEditPreviewInfo').textContent = (d.resolved ? d.resolved + ' · ' : '') + fbItemsSummary(d);
        })
        .catch(function (err) {
            show('fbEditPreview', false);
            showNotification(errMsg(err), 'error');
        })
        .finally(function () { setBusy(btn, false); });
}

// ---------- Ejecutar ahora ----------
function fbOpenRun(id) {
    const t = fb.tasks.find(function (x) { return x.id === id; });
    if (!t) return;
    fb.runTaskId = id;
    $('fbRunInfo').innerHTML = '<div style="font-weight:600;margin-bottom:8px;">' + esc(t.name) + '</div>' +
        '<div class="fb-route">' + fbEndpointHtml(t.source) + icon('arrow-right', 'route-arrow') + fbEndpointHtml(t.destination) + '</div>' +
        (t.source_resolved ? '<div class="fb-resolved">Hoy procesa: <code>' + esc(t.source_resolved) + '</code></div>' : '') +
        (t.mode === 'move'
            ? '<div class="callout callout--warning" style="margin:12px 0 0;">' + icon('alert') +
              '<div>Modo mover: cada archivo se elimina del origen después de copiarlo y verificarlo.</div></div>'
            : '');
    $('fbRunTitle').textContent = 'Buscando elementos…';
    $('fbRunList').innerHTML = '<div class="empty-state" style="padding:28px;"><span class="spinner"></span></div>';
    $('fbRunHint').textContent = '';
    const sa = $('fbRunSelectAll');
    sa.checked = false;
    sa.indeterminate = false;
    fbShowView('run');

    fbApi('/preview', 'POST', { task_id: id })
        .then(function (d) {
            if (fb.view !== 'run' || fb.runTaskId !== id) return;
            fbRenderItems($('fbRunList'), d.items, true);
            $('fbRunTitle').textContent = fbItemsSummary(d);
            $('fbRunHint').textContent = d.items.some(function (i) { return !i.eligible; })
                ? 'Los elementos «Reciente» no se procesan en la ejecución programada, pero puedes incluirlos ahora manualmente.'
                : '';
            fbRunUpdate();
        })
        .catch(function (err) {
            if (fb.view !== 'run' || fb.runTaskId !== id) return;
            $('fbRunTitle').textContent = 'No se pudo leer el origen';
            $('fbRunList').innerHTML = '<div class="empty-state is-error" style="padding:24px 16px;"><div class="empty-icon">' + icon('alert') + '</div>' +
                '<span>' + esc(errMsg(err)) + '</span></div>';
        });
}

function fbRunUpdate() {
    const total = document.querySelectorAll('.fb-run-cb').length;
    const checked = document.querySelectorAll('.fb-run-cb:checked').length;
    const sa = $('fbRunSelectAll');
    sa.checked = total > 0 && checked === total;
    sa.indeterminate = checked > 0 && checked < total;
    const btn = $('fbRunBtn');
    if (btn && !btn.classList.contains('is-busy')) {
        btn.disabled = checked === 0;
        btn.querySelector('span').textContent = 'Ejecutar (' + checked + ')';
    }
}

async function fbExecuteRun() {
    const t = fb.tasks.find(function (x) { return x.id === fb.runTaskId; });
    if (!t) return;
    const paths = Array.prototype.map.call(document.querySelectorAll('.fb-run-cb:checked'), function (cb) { return cb.value; });
    if (!paths.length) {
        showNotification('Selecciona al menos un elemento', 'warning');
        return;
    }
    if (t.mode === 'move') {
        const ok = await confirmDialog({
            title: '¿Mover ' + paths.length + ' elemento(s)?',
            html: detailListHtml([
                ['Origen', fbHostName(t.source.host_id) + ' · ' + t.source.path, true],
                ['Destino', fbHostName(t.destination.host_id) + ' · ' + t.destination.path, true]
            ]) + '<p style="margin-top:10px;">Cada archivo se eliminará del origen después de copiarlo y verificarlo.</p>',
            confirmText: 'Mover',
            variant: 'warning',
            icon: 'copy'
        });
        if (!ok) return;
    }
    const btn = $('fbRunBtn');
    setBusy(btn, true, 'Iniciando…');
    fbApi('/tasks/' + encodeURIComponent(t.id) + '/run', 'POST', { paths: paths })
        .then(function () {
            fb.dismissedJob = null;
            fbShowView('tasks');
            return fbLoadState();
        })
        .then(function () { fbSchedulePoll(600); })
        .catch(function (err) {
            showNotification(errMsg(err), 'error');
            setBusy(btn, false);
            fbRunUpdate();
        });
}

// ---------- Hosts ----------
function fbRenderHosts() {
    const list = $('fbHostList');
    if (!list) return;
    const local = '<div class="fb-host-row">' +
        '<div class="server-icon">' + icon('monitor') + '</div>' +
        '<div class="grow"><strong>Local (contenedor)</strong>' +
        '<div class="fb-host-sub">Rutas del contenedor; requieren volúmenes montados en docker-compose</div></div>' +
        '<span class="badge no-dot">Integrado</span></div>';
    const rows = fb.hosts.map(function (h) {
        return '<div class="fb-host-row">' +
            '<div class="server-icon">' + icon('server') + '</div>' +
            '<div class="grow"><strong>' + esc(h.name) + '</strong>' +
            '<div class="fb-host-sub">' + esc(h.user) + '@' + esc(h.host) + ':' + esc(h.port) + '</div></div>' +
            '<span class="fb-host-usage">' + (h.used_by ? 'En ' + h.used_by + ' tarea(s)' : 'Sin uso') + '</span>' +
            '<div class="fb-task-actions">' +
            '<button class="btn btn-secondary btn-sm" type="button" data-fb-host="test" data-id="' + esc(h.id) + '">' + icon('zap') + '<span>Probar</span></button>' +
            '<button class="icon-btn icon-btn-sm primary" type="button" data-fb-host="edit" data-id="' + esc(h.id) + '" title="Editar" aria-label="Editar">' + icon('edit') + '</button>' +
            '<button class="icon-btn icon-btn-sm danger" type="button" data-fb-host="delete" data-id="' + esc(h.id) + '" title="Eliminar" aria-label="Eliminar">' + icon('trash') + '</button>' +
            '</div></div>';
    }).join('');
    list.innerHTML = local + rows + (fb.hosts.length ? '' :
        '<div class="empty-state" style="padding:22px 16px;"><span>Agrega un host remoto (SSH) para usarlo como origen o destino de tus tareas.</span></div>');
}

function fbFillHostForm(h) {
    $('fbHostId').value = h ? h.id : '';
    $('fbHostName').value = h ? h.name : '';
    $('fbHostAddr').value = h ? h.host : '';
    $('fbHostPort').value = h ? h.port : 22;
    $('fbHostUser').value = h ? h.user : '';
    const pass = $('fbHostPass');
    pass.value = '';
    pass.placeholder = h && h.has_password ? 'Sin cambios' : '••••••';
    show('fbHostPassHint', !!(h && h.has_password));
    show('fbHostTestResult', false);
}

function fbNewHost() {
    fbFillHostForm(null);
    fbShowView('hostEdit');
    $('fbHostName').focus();
}

function fbEditHost(id) {
    const h = fbHostById(id);
    if (!h) return;
    fb.hostReturn = null;
    fbFillHostForm(h);
    fbShowView('hostEdit');
}

function fbCollectHost() {
    return {
        id: $('fbHostId').value || undefined,
        name: $('fbHostName').value.trim(),
        host: $('fbHostAddr').value.trim(),
        port: parseInt($('fbHostPort').value, 10) || 22,
        user: $('fbHostUser').value.trim(),
        password: $('fbHostPass').value || null   // null = conservar la guardada
    };
}

function fbSaveHost() {
    const h = fbCollectHost();
    const missing = !h.name ? ['fbHostName', 'Ingresa un nombre para el host']
        : !h.host ? ['fbHostAddr', 'Ingresa el host o IP']
        : !h.user ? ['fbHostUser', 'Ingresa el usuario SSH'] : null;
    if (missing) {
        showNotification(missing[1], 'warning');
        $(missing[0]).focus();
        return;
    }
    const btn = $('fbSaveHostBtn');
    setBusy(btn, true, 'Guardando…');
    fbApi('/hosts', 'POST', h)
        .then(function (d) {
            showNotification(h.id ? 'Host actualizado' : 'Host agregado', 'success');
            return fbLoadState().then(function () {
                const ret = fb.hostReturn;
                fb.hostReturn = null;
                if (ret) {
                    fbShowView('taskEdit');
                    fbSetSelect(ret, d.host.id);
                } else {
                    fbShowView('hosts');
                }
            });
        })
        .catch(function (err) { showNotification(errMsg(err), 'error'); })
        .finally(function () { setBusy(btn, false); });
}

function fbShowTestResult(ok, msg) {
    const el = $('fbHostTestResult');
    el.className = 'callout ' + (ok ? 'callout--success' : 'callout--danger');
    el.innerHTML = icon(ok ? 'check-circle' : 'x-circle') + '<div>' + esc(msg) + '</div>';
    show(el, true);
}

function fbTestHost(payload, btn, inForm) {
    setBusy(btn, true, 'Probando…');
    fbApi('/hosts/test', 'POST', payload)
        .then(function (d) {
            if (inForm) fbShowTestResult(true, d.message);
            else showNotification(d.message, 'success');
        })
        .catch(function (err) {
            if (inForm) fbShowTestResult(false, errMsg(err));
            else showNotification(errMsg(err), 'error');
        })
        .finally(function () { setBusy(btn, false); });
}

function fbTestHostForm() {
    const h = fbCollectHost();
    if (!h.host || !h.user) {
        showNotification('Ingresa el host y el usuario para probar la conexión', 'warning');
        return;
    }
    fbTestHost(h, $('fbTestHostBtn'), true);
}

async function fbDeleteHost(id) {
    const h = fbHostById(id);
    if (!h) return;
    if (h.used_by) {
        showNotification('No se puede eliminar: el host se usa en ' + h.used_by + ' tarea(s)', 'warning');
        return;
    }
    const ok = await confirmDialog({
        title: '¿Eliminar el host «' + h.name + '»?',
        message: 'Se eliminan su dirección y credenciales guardadas.',
        confirmText: 'Eliminar',
        icon: 'trash'
    });
    if (!ok) return;
    fbApi('/hosts/' + encodeURIComponent(id), 'DELETE')
        .then(function () { showNotification('Host eliminado', 'success'); fbLoadState(); })
        .catch(function (err) { showNotification(errMsg(err), 'error'); });
}

function initFilesBackup() {
    $('fbTaskList').addEventListener('click', function (e) {
        const b = e.target.closest('[data-fb-action]');
        if (!b || b.disabled) return;
        if (b.dataset.fbAction === 'history') openHistoryModal({ select: b.dataset.run });
        else if (b.dataset.fbAction === 'run') fbOpenRun(b.dataset.id);
        else if (b.dataset.fbAction === 'edit') fbEditTask(b.dataset.id);
        else if (b.dataset.fbAction === 'delete') fbDeleteTask(b.dataset.id);
    });
    $('fbHostList').addEventListener('click', function (e) {
        const b = e.target.closest('[data-fb-host]');
        if (!b) return;
        const h = fbHostById(b.dataset.id);
        if (b.dataset.fbHost === 'test' && h) {
            fbTestHost({ id: h.id, name: h.name, host: h.host, port: h.port, user: h.user }, b, false);
        } else if (b.dataset.fbHost === 'edit') {
            fbEditHost(b.dataset.id);
        } else if (b.dataset.fbHost === 'delete') {
            fbDeleteHost(b.dataset.id);
        }
    });
    document.querySelectorAll('[data-fb-tab]').forEach(function (b) {
        b.addEventListener('click', function () {
            fb.hostReturn = null;
            fbShowView(b.dataset.fbTab === 'hosts' ? 'hosts' : 'tasks');
        });
    });
    ['fbSrcHost', 'fbDstHost'].forEach(function (id) {
        $(id).addEventListener('change', function (e) { fbOnHostSelectChange(e.target); });
    });
    $('fbRunList').addEventListener('change', function (e) {
        if (e.target.classList.contains('fb-run-cb')) fbRunUpdate();
    });
    $('fbRunSelectAll').addEventListener('change', function () {
        const checked = $('fbRunSelectAll').checked;
        document.querySelectorAll('.fb-run-cb').forEach(function (cb) { cb.checked = checked; });
        fbRunUpdate();
    });
}

// ==========================================================================
// Historial de ejecuciones y logs del sistema
// ==========================================================================
const HV_STATUS = {
    success: { label: 'Exitoso', badge: 'badge-success' },
    partial: { label: 'Parcial', badge: 'badge-warning' },
    error: { label: 'Falló', badge: 'badge-danger' },
    cancelled: { label: 'Cancelado', badge: '' },
    ok: { label: 'OK', badge: 'badge-success' }
};
const HV_TRIGGER = { scheduled: 'Programado', manual: 'Manual', desconocido: 'Registro anterior' };
const hv = {
    kind: '', status: '', q: '', runs: [], total: 0, selected: null,
    reqId: 0, detailReq: 0, searchTimer: null, logLines: [], sysLines: [], sysReq: 0
};

function openHistoryModal(opts) {
    opts = opts || {};
    // Filtros por defecto: así la ejecución pedida siempre aparece en la lista
    hv.kind = ''; hv.status = ''; hv.q = '';
    document.querySelectorAll('[data-hv-kind]').forEach(function (b) { b.classList.toggle('is-active', b.dataset.hvKind === ''); });
    $('hvStatus').value = '';
    $('hvSearch').value = '';
    hvShowTab('runs');
    openModal('historyModal');
    hvLoadRuns(false, opts.select);
}

function closeHistoryModal() {
    closeModal('historyModal');
}

function openHistoryFromStatus() {
    const d = _lastStatusDetail || {};
    openHistoryModal({ select: d.run_id || 'latest-db' });
}

function hvShowTab(tab) {
    show('hvRuns', tab === 'runs');
    show('hvSystem', tab === 'system');
    document.querySelectorAll('[data-hv-tab]').forEach(function (b) {
        const active = b.dataset.hvTab === tab;
        b.classList.toggle('is-active', active);
        b.setAttribute('aria-selected', String(active));
    });
    if (tab === 'system') hvLoadSystemLog();
}

function hvStatusBadge(status) {
    const st = HV_STATUS[status] || { label: status || '—', badge: '' };
    return '<span class="badge ' + st.badge + '">' + esc(st.label) + '</span>';
}

function hvLoadRuns(append, select) {
    const reqId = ++hv.reqId;
    const offset = append ? hv.runs.length : 0;
    if (!append) {
        $('hvList').innerHTML = '<div class="skeleton" style="height:64px;border-radius:10px;"></div>' +
            '<div class="skeleton" style="height:64px;border-radius:10px;"></div>' +
            '<div class="skeleton" style="height:64px;border-radius:10px;"></div>';
    }
    const params = new URLSearchParams({ kind: hv.kind, status: hv.status, q: hv.q, limit: 50, offset: offset });
    return fetchJSON('/api/history?' + params.toString())
        .then(function (d) {
            if (reqId !== hv.reqId) return;
            if (d.status !== 'success') throw new Error(d.message || 'Respuesta inválida');
            hv.runs = append ? hv.runs.concat(d.runs) : d.runs;
            hv.total = d.total;
            $('hvTotal').textContent = d.total;
            hvRenderList();
            if (append) return;
            let target = select;
            if (select === 'latest-db') {
                const db = hv.runs.find(function (r) { return r.kind === 'db'; });
                target = db ? db.id : null;
            }
            hvSelect(target || (hv.runs[0] ? hv.runs[0].id : null));
        })
        .catch(function (err) {
            if (reqId !== hv.reqId) return;
            $('hvList').innerHTML = '<div class="empty-state is-error"><div class="empty-icon">' + icon('alert') + '</div>' +
                '<span>' + esc(errMsg(err)) + '</span></div>';
        });
}

function hvLoadMore() {
    hvLoadRuns(true);
}

function hvRenderList() {
    const list = $('hvList');
    if (!hv.runs.length) {
        list.innerHTML = '<div class="empty-state"><div class="empty-icon">' + icon('inbox') + '</div>' +
            '<strong>Sin ejecuciones</strong><span>No hay registros con estos filtros.</span></div>';
        show('hvMore', false);
        if (!hv.selected) hvRenderEmptyDetail();
        return;
    }
    list.innerHTML = hv.runs.map(function (r) {
        return '<button type="button" class="hv-item' + (r.id === hv.selected ? ' is-active' : '') + '" data-run="' + esc(r.id) + '">' +
            '<span class="hv-item-icon ' + (r.kind === 'db' ? 'kind-db' : 'kind-files') + '">' + icon(r.kind === 'db' ? 'database' : 'copy') + '</span>' +
            '<span class="hv-item-main">' +
            '<span class="hv-item-top"><strong>' + esc(r.name) + '</strong>' + hvStatusBadge(r.status) + '</span>' +
            '<span class="hv-item-meta">' + formatDateTime(r.started_at) + ' · ' + formatDuration(r.duration_s || 0) +
            ' · ' + esc(HV_TRIGGER[r.trigger] || r.trigger || '') + '</span>' +
            '<span class="hv-item-sum">' + esc(r.summary || '') + '</span>' +
            '</span></button>';
    }).join('');
    show('hvMore', hv.runs.length < hv.total);
    const moreBtn = $('hvMore');
    moreBtn.textContent = 'Cargar más (' + (hv.total - hv.runs.length) + ' restantes)';
}

function hvRenderEmptyDetail() {
    $('hvDetail').innerHTML = '<div class="empty-state"><div class="empty-icon">' + icon('list') + '</div>' +
        '<strong>Selecciona una ejecución</strong><span>Verás el resultado de cada base o carpeta y el log completo.</span></div>';
}

function hvSelect(id) {
    hv.selected = id;
    document.querySelectorAll('#hvList .hv-item').forEach(function (b) {
        b.classList.toggle('is-active', b.dataset.run === id);
    });
    if (!id) {
        hvRenderEmptyDetail();
        return;
    }
    const reqId = ++hv.detailReq;
    $('hvDetail').innerHTML = '<div class="empty-state"><span class="spinner"></span></div>';
    fetchJSON('/api/history/' + encodeURIComponent(id))
        .then(function (d) {
            if (reqId !== hv.detailReq) return;
            if (d.status !== 'success') throw new Error(d.message || 'No encontrada');
            hvRenderDetail(d.run, d.log);
        })
        .catch(function (err) {
            if (reqId !== hv.detailReq) return;
            $('hvDetail').innerHTML = '<div class="empty-state is-error"><div class="empty-icon">' + icon('alert') + '</div>' +
                '<span>' + esc(errMsg(err)) + '</span></div>';
        });
}

function hvRenderDetail(run, log) {
    const items = run.items || [];
    const failed = items.filter(function (i) { return i.status !== 'ok'; }).length;
    const meta = [
        ['Inicio', formatDateTime(run.started_at)],
        ['Fin', formatDateTime(run.finished_at)],
        ['Duración', formatDuration(run.duration_s || 0)],
        ['Disparo', HV_TRIGGER[run.trigger] || run.trigger || '—'],
        ['Origen', run.source || '—'],
        ['Destino', run.destination || '—'],
        ['Volumen', formatBytes(run.bytes || 0)]
    ];
    if (run.mode) meta.splice(4, 0, ['Modo', run.mode === 'move' ? 'Mover' : 'Copiar']);

    const itemsLabel = run.kind === 'db' ? 'Base de datos' : 'Elemento';
    const rows = items.map(function (i) {
        return '<tr class="' + (i.status === 'ok' ? '' : 'is-failed') + '">' +
            '<td class="col-name">' + esc(i.name) + '</td>' +
            '<td>' + hvStatusBadge(i.status === 'ok' ? 'ok' : 'error') + '</td>' +
            '<td class="hv-item-detail">' + esc(i.detail || '') + '</td>' +
            '<td class="col-rows">' + (i.size !== null && i.size !== undefined ? formatBytes(i.size) : '—') + '</td></tr>';
    }).join('');

    $('hvDetail').innerHTML =
        '<div class="hv-detail-head">' +
        '<span class="hv-item-icon ' + (run.kind === 'db' ? 'kind-db' : 'kind-files') + '">' + icon(run.kind === 'db' ? 'database' : 'copy') + '</span>' +
        '<div style="flex:1;min-width:0;"><div class="hv-detail-title"><strong>' + esc(run.name) + '</strong>' + hvStatusBadge(run.status) + '</div>' +
        '<div class="muted" style="font-size:13px;">' + esc(run.summary || '') + (failed ? ' · ' + failed + ' con error' : '') + '</div></div>' +
        '</div>' +
        (run.imported ? '<div class="callout" style="margin-bottom:14px;">' + icon('info') +
            '<div>Registro reconstruido a partir del log anterior a la existencia del historial.</div></div>' : '') +
        '<dl class="hv-meta">' + meta.map(function (m) {
            return '<div><dt>' + esc(m[0]) + '</dt><dd>' + esc(m[1]) + '</dd></div>';
        }).join('') + '</dl>' +
        (items.length
            ? '<div class="summary-wrap"><table class="summary-table hv-items"><thead><tr><th>' + itemsLabel + '</th><th>Estado</th><th>Detalle</th>' +
              '<th class="col-rows">Tamaño</th></tr></thead><tbody>' + rows + '</tbody></table></div>'
            : '') +
        '<div class="hv-log-head"><strong>Log de la ejecución</strong>' +
        '<div class="hv-search"><svg class="icon"><use href="#i-search"/></svg>' +
        '<input type="search" id="hvLogFilter" class="form-control" placeholder="Filtrar log…" autocomplete="off"></div>' +
        '<label class="inline-check"><input type="checkbox" id="hvLogErrors"> Solo errores</label>' +
        (log !== null && log !== undefined
            ? '<a class="btn btn-secondary btn-sm" href="/api/history/' + encodeURIComponent(run.id) + '/log" download>' +
              icon('download') + '<span>Descargar</span></a>'
            : '') +
        '</div>' +
        '<div class="hv-log-count" id="hvLogCount"></div>' +
        '<div id="hvLog" class="terminal terminal--tall"></div>';

    hv.logLines = log ? log.replace(/\n$/, '').split('\n') : [];
    hvRenderLog();
}

function hvFilterLines(lines, query, errorsOnly) {
    const q = (query || '').trim().toLowerCase();
    return lines.filter(function (l) {
        if (errorsOnly && classifyLogLine(l) !== 'is-error' && classifyLogLine(l) !== 'is-warn') return false;
        return !q || l.toLowerCase().indexOf(q) !== -1;
    });
}

function hvRenderTerminal(el, lines, emptyText) {
    el.innerHTML = lines.length
        ? lines.map(function (l) { return '<div class="terminal-line ' + classifyLogLine(l) + '">' + esc(l) + '</div>'; }).join('')
        : '<div class="terminal-empty">' + esc(emptyText) + '</div>';
}

function hvRenderLog() {
    const el = $('hvLog');
    if (!el) return;
    if (!hv.logLines.length) {
        hvRenderTerminal(el, [], 'Esta ejecución no tiene log guardado.');
        $('hvLogCount').textContent = '';
        return;
    }
    const filterEl = $('hvLogFilter');
    const lines = hvFilterLines(hv.logLines, filterEl ? filterEl.value : '', $('hvLogErrors') && $('hvLogErrors').checked);
    hvRenderTerminal(el, lines, 'Ninguna línea coincide con el filtro.');
    $('hvLogCount').textContent = lines.length === hv.logLines.length
        ? hv.logLines.length + ' línea(s)'
        : lines.length + ' de ' + hv.logLines.length + ' línea(s)';
}

function hvLoadSystemLog() {
    const reqId = ++hv.sysReq;
    const file = $('hvSysFile').value;
    const lines = $('hvSysLines').value;
    const btn = $('hvSysRefresh');
    setBusy(btn, true, 'Cargando…');
    fetchJSON('/api/system-logs?file=' + encodeURIComponent(file) + '&lines=' + encodeURIComponent(lines))
        .then(function (d) {
            if (reqId !== hv.sysReq) return;
            if (d.status !== 'success') throw new Error(d.message || 'No disponible');
            hv.sysLines = d.lines || [];
            hv.sysMeta = d.file + ' · ' + formatBytes(d.size || 0) + ' en total';
            hvRenderSystemLog(true);
        })
        .catch(function (err) {
            if (reqId !== hv.sysReq) return;
            hv.sysLines = [];
            hv.sysMeta = '';
            hvRenderTerminal($('hvSysLog'), [], 'Error: ' + errMsg(err));
        })
        .finally(function () { setBusy(btn, false); });
}

function hvRenderSystemLog(scrollToEnd) {
    const el = $('hvSysLog');
    const lines = hvFilterLines(hv.sysLines, $('hvSysFilter').value, $('hvSysErrors').checked);
    hvRenderTerminal(el, lines, hv.sysLines.length ? 'Ninguna línea coincide con el filtro.' : 'El archivo está vacío.');
    $('hvSysMeta').textContent = (hv.sysMeta ? hv.sysMeta + ' · ' : '') + 'mostrando ' + lines.length +
        (lines.length !== hv.sysLines.length ? ' de ' + hv.sysLines.length : '') + ' línea(s)';
    if (scrollToEnd) el.scrollTop = el.scrollHeight;
}

function initHistory() {
    document.querySelectorAll('[data-hv-tab]').forEach(function (b) {
        b.addEventListener('click', function () { hvShowTab(b.dataset.hvTab); });
    });
    document.querySelectorAll('[data-hv-kind]').forEach(function (b) {
        b.addEventListener('click', function () {
            document.querySelectorAll('[data-hv-kind]').forEach(function (x) { x.classList.toggle('is-active', x === b); });
            hv.kind = b.dataset.hvKind;
            hvLoadRuns(false);
        });
    });
    $('hvStatus').addEventListener('change', function () {
        hv.status = $('hvStatus').value;
        hvLoadRuns(false);
    });
    $('hvSearch').addEventListener('input', function () {
        clearTimeout(hv.searchTimer);
        hv.searchTimer = setTimeout(function () {
            hv.q = $('hvSearch').value.trim();
            hvLoadRuns(false);
        }, 300);
    });
    $('hvList').addEventListener('click', function (e) {
        const b = e.target.closest('[data-run]');
        if (b) hvSelect(b.dataset.run);
    });
    $('hvDetail').addEventListener('input', function (e) {
        if (e.target.id === 'hvLogFilter') hvRenderLog();
    });
    $('hvDetail').addEventListener('change', function (e) {
        if (e.target.id === 'hvLogErrors') hvRenderLog();
    });
    $('hvSysFile').addEventListener('change', hvLoadSystemLog);
    $('hvSysLines').addEventListener('change', hvLoadSystemLog);
    $('hvSysFilter').addEventListener('input', function () { hvRenderSystemLog(false); });
    $('hvSysErrors').addEventListener('change', function () { hvRenderSystemLog(false); });
}

// ==========================================================================
// Backups agrupados por día con paginación
// ==========================================================================
let currentPage = 1;
const BACKUPS_PER_PAGE = 10;
const expandedGroups = new Set();
let _backupsSig = '';
let _backupsReqId = 0;

function loadGroupedBackups(page, opts) {
    opts = opts || {};
    const silent = !!opts.silent;
    const container = $('backupsContainer');
    if (!silent && container.querySelector('.data-table thead')) container.classList.add('is-loading');
    const reqId = ++_backupsReqId;

    return fetchJSON('/api/backups-grouped?page=' + page + '&per_page=' + BACKUPS_PER_PAGE)
        .then(function (data) {
            if (reqId !== _backupsReqId) return;
            if (data.status !== 'success') throw new Error(data.message || 'Respuesta inválida del servidor');
            // Si el usuario empezó a interactuar mientras llegaba la respuesta, no tocar la tabla
            if (silent && isUserBusy()) return;
            const sig = JSON.stringify(data);
            if (silent && sig === _backupsSig) return; // sin cambios → no se toca el DOM
            _backupsSig = sig;
            currentPage = data.page || page;
            renderGroupedBackups(data);
        })
        .catch(function (err) {
            if (reqId !== _backupsReqId) return;
            if (!silent) {
                _backupsSig = '';
                container.innerHTML = '<div class="empty-state is-error"><div class="empty-icon">' + icon('alert') + '</div>' +
                    '<strong>Error al cargar backups</strong><span>' + esc(errMsg(err)) + '</span></div>';
                $('backupsSummary').textContent = 'No disponible';
                $('backupsPagination').innerHTML = '';
            }
            throw err;
        })
        .finally(function () {
            if (reqId === _backupsReqId) container.classList.remove('is-loading');
        });
}

function hostPill(host) {
    return host ? '<span class="pill-mono" title="IP de origen">' + esc(host) + '</span>' : '<span class="muted">—</span>';
}

function renderGroupedBackups(data) {
    const container = $('backupsContainer');
    const groups = data.groups || [];

    $('backupsSummary').textContent = (data.total_backups || 0) + ' respaldo(s) en ' + (data.total_groups || 0) + ' día(s)';

    if (groups.length === 0) {
        container.innerHTML = '<div class="empty-state"><div class="empty-icon">' + icon('inbox') + '</div>' +
            '<strong>No hay backups disponibles</strong>' +
            '<span>Ejecuta un backup manual o espera al respaldo programado.</span></div>';
        renderPagination(data);
        updateBulkActions();
        return;
    }

    let html = '<table class="data-table"><thead><tr>' +
        '<th class="checkbox-cell"><input type="checkbox" id="selectAll" title="Seleccionar todos" aria-label="Seleccionar todos"></th>' +
        '<th>Fecha</th>' +
        '<th class="hide-sm">Bases de datos</th>' +
        '<th class="hide-md">Origen</th>' +
        '<th class="center">Respaldos</th>' +
        '<th class="num">Tamaño total</th>' +
        '</tr></thead><tbody>';

    groups.forEach(function (g) {
        const key = g.date_key;
        const expanded = expandedGroups.has(key);
        const dbs = g.databases || [];
        const MAX_TAGS = 4;
        const tags = dbs.slice(0, MAX_TAGS).map(function (d) { return '<span class="db-tag">' + esc(d) + '</span>'; }).join('') +
            (dbs.length > MAX_TAGS ? '<span class="db-tag more">+' + (dbs.length - MAX_TAGS) + '</span>' : '');
        const hosts = (g.hosts && g.hosts.length) ? g.hosts.map(hostPill).join(' ') : '<span class="muted">—</span>';

        html += '<tr class="group-row' + (expanded ? ' is-expanded' : '') + '" data-key="' + esc(key) + '" tabindex="0" aria-expanded="' + expanded + '">' +
            '<td class="checkbox-cell"><input type="checkbox" class="group-checkbox" data-date="' + esc(key) + '" aria-label="Seleccionar todos los backups del día"></td>' +
            '<td><div class="group-date">' + icon('chevron-right', 'chevron') + '<span>' + esc(g.date) + '</span></div></td>' +
            '<td class="db-cell hide-sm" title="' + esc(dbs.join(', ')) + '">' + tags + '</td>' +
            '<td class="hide-md">' + hosts + '</td>' +
            '<td class="center"><span class="count-pill">' + esc(g.count) + '</span></td>' +
            '<td class="num">' + esc(g.total_size) + '</td>' +
            '</tr>';

        html += '<tr class="detail-row" id="detail-' + esc(key) + '"' + (expanded ? '' : ' hidden') + '><td colspan="6"><div class="detail-inner">' +
            '<table class="detail-table"><thead><tr>' +
            '<th class="checkbox-cell"></th><th>Fecha / hora</th><th>Base de datos</th><th class="hide-md">Origen</th>' +
            '<th class="num hide-sm">Tamaño</th><th class="hide-sm">Estado</th><th class="actions"><span class="hide-sm">Acciones</span></th>' +
            '</tr></thead><tbody>';

        (g.backups || []).forEach(function (b) {
            html += '<tr>' +
                '<td class="checkbox-cell"><input type="checkbox" class="backup-checkbox" value="' + esc(b.filename) + '" data-group="' + esc(key) + '" aria-label="Seleccionar ' + esc(b.database) + '"></td>' +
                '<td class="dt-time">' + esc(b.datetime) + '</td>' +
                '<td class="dt-db">' + esc(b.database) + '</td>' +
                '<td class="hide-md">' + hostPill(b.host) + '</td>' +
                '<td class="num hide-sm">' + esc(b.size) + '</td>' +
                '<td class="hide-sm"><span class="badge badge-success">Completo</span></td>' +
                '<td class="actions">' +
                '<button class="icon-btn icon-btn-sm primary" type="button" data-action="restore" data-file="' + esc(b.filename) + '" data-db="' + esc(b.database) + '" title="Restaurar" aria-label="Restaurar">' + icon('restore') + '</button>' +
                '<button class="icon-btn icon-btn-sm danger" type="button" data-action="delete" data-file="' + esc(b.filename) + '" title="Eliminar" aria-label="Eliminar">' + icon('trash') + '</button>' +
                '</td></tr>';
        });
        html += '</tbody></table></div></td></tr>';
    });

    html += '</tbody></table>';
    container.innerHTML = html;
    renderPagination(data);
    updateBulkActions();
}

function toggleGroup(dateKey) {
    const detailRow = document.getElementById('detail-' + dateKey);
    if (!detailRow) return;
    const row = $('backupsContainer').querySelector('.group-row[data-key="' + CSS.escape(dateKey) + '"]');
    const expand = detailRow.hidden;
    detailRow.hidden = !expand;
    if (row) {
        row.classList.toggle('is-expanded', expand);
        row.setAttribute('aria-expanded', String(expand));
    }
    if (expand) expandedGroups.add(dateKey);
    else expandedGroups.delete(dateKey);
}

function toggleGroupSelect(groupCheckbox) {
    const dateKey = groupCheckbox.dataset.date;
    const detailRow = document.getElementById('detail-' + dateKey);
    if (!detailRow) return;
    detailRow.querySelectorAll('.backup-checkbox').forEach(function (cb) { cb.checked = groupCheckbox.checked; });
    groupCheckbox.indeterminate = false;
    if (groupCheckbox.checked && detailRow.hidden) toggleGroup(dateKey);
    updateBulkActions();
}

function syncGroupCheckbox(dateKey) {
    const detailRow = document.getElementById('detail-' + dateKey);
    const groupCb = $('backupsContainer').querySelector('.group-checkbox[data-date="' + CSS.escape(dateKey) + '"]');
    if (!detailRow || !groupCb) return;
    const all = detailRow.querySelectorAll('.backup-checkbox').length;
    const checked = detailRow.querySelectorAll('.backup-checkbox:checked').length;
    groupCb.checked = all > 0 && checked === all;
    groupCb.indeterminate = checked > 0 && checked < all;
}

function toggleSelectAll() {
    const checked = $('selectAll').checked;
    document.querySelectorAll('#backupsContainer .backup-checkbox, #backupsContainer .group-checkbox').forEach(function (cb) {
        cb.checked = checked;
        cb.indeterminate = false;
    });
    updateBulkActions();
}

function updateBulkActions() {
    const total = document.querySelectorAll('#backupsContainer .backup-checkbox').length;
    const count = document.querySelectorAll('#backupsContainer .backup-checkbox:checked').length;
    const bar = $('bulkActions');
    $('selectedCount').textContent = count;
    bar.classList.toggle('show', count > 0);
    const selectAll = $('selectAll');
    if (selectAll) {
        selectAll.checked = total > 0 && count === total;
        selectAll.indeterminate = count > 0 && count < total;
    }
}

function clearSelection() {
    document.querySelectorAll('#backupsContainer input[type="checkbox"]').forEach(function (cb) {
        cb.checked = false;
        cb.indeterminate = false;
    });
    updateBulkActions();
}

function renderPagination(data) {
    const container = $('backupsPagination');
    if (!container) return;
    if (!data.total_pages || data.total_pages <= 1) {
        container.innerHTML = '';
        return;
    }
    const p = data.page;
    const total = data.total_pages;
    const btn = function (page, content, opts) {
        opts = opts || {};
        return '<button class="page-btn' + (opts.active ? ' active' : '') + '" type="button" data-page="' + page + '"' +
            (opts.disabled ? ' disabled' : '') + (opts.label ? ' aria-label="' + opts.label + '" title="' + opts.label + '"' : '') + '>' +
            content + '</button>';
    };

    let html = '<div class="pagination">' +
        '<span class="page-info">Página ' + p + ' de ' + total + ' · ' + data.total_groups + ' día(s) · ' + data.total_backups + ' respaldo(s)</span>' +
        '<div class="page-btns">' +
        btn(1, icon('chevrons-left'), { disabled: p === 1, label: 'Primera página' }) +
        btn(p - 1, icon('chevron-left'), { disabled: p === 1, label: 'Página anterior' });
    const s = Math.max(1, p - 2);
    const e = Math.min(total, p + 2);
    for (let i = s; i <= e; i++) html += btn(i, String(i), { active: i === p });
    html += btn(p + 1, icon('chevron-right'), { disabled: p === total, label: 'Página siguiente' }) +
        btn(total, icon('chevrons-right'), { disabled: p === total, label: 'Última página' }) +
        '</div></div>';
    container.innerHTML = html;
}

async function deleteSelectedBackups() {
    const filenames = Array.prototype.map.call(
        document.querySelectorAll('#backupsContainer .backup-checkbox:checked'),
        function (cb) { return cb.value; }
    );
    if (filenames.length === 0) {
        showNotification('No hay backups seleccionados', 'warning');
        return;
    }

    const ok = await confirmDialog({
        title: '¿Eliminar ' + filenames.length + ' backup(s)?',
        message: 'Los archivos seleccionados se eliminarán permanentemente. Esta acción no se puede deshacer.',
        confirmText: 'Eliminar',
        icon: 'trash'
    });
    if (!ok) return;

    postJSON('/api/delete-multiple-backups', { filenames: filenames })
        .then(function (data) {
            if (data.status === 'success') {
                showNotification(data.deleted + ' backup(s) eliminado(s) correctamente', 'success');
                refreshData();
            } else {
                showNotification('Error: ' + data.message, 'error');
            }
        })
        .catch(function (err) { showNotification('Error de conexión: ' + errMsg(err), 'error'); });
}

async function deleteBackupAndReload(filename) {
    const ok = await confirmDialog({
        title: '¿Eliminar este backup?',
        html: detailListHtml([['Archivo', filename, true]]) +
            '<p style="margin-top:10px;">Esta acción no se puede deshacer.</p>',
        confirmText: 'Eliminar',
        icon: 'trash'
    });
    if (!ok) return;

    postJSON('/api/delete-backup', { filename: filename })
        .then(function (data) {
            if (data.status === 'success') {
                showNotification('Backup eliminado correctamente', 'success');
                refreshData();
            } else {
                showNotification('Error: ' + data.message, 'error');
            }
        })
        .catch(function (err) { showNotification('Error de conexión: ' + errMsg(err), 'error'); });
}

// ==========================================================================
// Inicialización
// ==========================================================================
function initEventDelegation() {
    const backups = $('backupsContainer');
    backups.addEventListener('click', function (e) {
        const actionBtn = e.target.closest('[data-action]');
        if (actionBtn) {
            if (actionBtn.dataset.action === 'restore') openRestoreModal(actionBtn.dataset.file, actionBtn.dataset.db);
            else if (actionBtn.dataset.action === 'delete') deleteBackupAndReload(actionBtn.dataset.file);
            return;
        }
        if (e.target.closest('.checkbox-cell')) return;
        const row = e.target.closest('.group-row');
        if (row) toggleGroup(row.dataset.key);
    });
    backups.addEventListener('keydown', function (e) {
        if ((e.key === 'Enter' || e.key === ' ') && e.target.classList.contains('group-row')) {
            e.preventDefault();
            toggleGroup(e.target.dataset.key);
        }
    });
    backups.addEventListener('change', function (e) {
        const t = e.target;
        if (t.id === 'selectAll') toggleSelectAll();
        else if (t.classList.contains('group-checkbox')) toggleGroupSelect(t);
        else if (t.classList.contains('backup-checkbox')) {
            syncGroupCheckbox(t.dataset.group);
            updateBulkActions();
        }
    });

    $('backupsPagination').addEventListener('click', function (e) {
        const b = e.target.closest('.page-btn');
        if (b && !b.disabled) loadGroupedBackups(parseInt(b.dataset.page, 10)).catch(function () { /* ya mostrado */ });
    });

    $('targetCardsContainer').addEventListener('click', function (e) {
        const b = e.target.closest('[data-action="target-restore"]');
        if (b) openTargetRestoreModal(parseInt(b.dataset.index, 10));
    });

    $('configDatabaseList').addEventListener('click', function (e) {
        const b = e.target.closest('[data-remove]');
        if (b) removeDatabase(parseInt(b.dataset.remove, 10));
    });

    $('confirmOk').addEventListener('click', function () { if (_confirmResolve) _confirmResolve(true); });
    $('confirmCancel').addEventListener('click', function () { if (_confirmResolve) _confirmResolve(false); });

    $('themeToggle').addEventListener('click', function () {
        const next = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
        document.documentElement.setAttribute('data-theme', next);
        try { localStorage.setItem('theme', next); } catch (err) { /* sin almacenamiento */ }
    });
}

function initAutoRefresh() {
    // Tic cada 5 s: actualiza la etiqueta "hace X s" y dispara el refresco silencioso cada 30 s
    setInterval(function () {
        updateLastUpdatedLabel();
        if (document.hidden) return;
        if (Date.now() >= _nextRefreshAt) refreshData({ silent: true });
    }, 5000);

    document.addEventListener('visibilitychange', function () {
        if (document.hidden) {
            if (_liveState === 'ok') setLiveState('paused');
        } else {
            if (_liveState === 'paused') setLiveState('ok');
            if (Date.now() >= _nextRefreshAt) refreshData({ silent: true });
        }
    });
}

document.addEventListener('DOMContentLoaded', function () {
    initEventDelegation();
    initFilesBackup();
    initHistory();
    loadRestoreTargetsSection();
    refreshData();
    checkRunningBackup();
    initAutoRefresh();
});
