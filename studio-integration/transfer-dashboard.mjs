// STRIMA Studio Upload Manager.
// Mount this module inside the existing Studio page using its authenticated Supabase client.
// Never expose a Supabase service-role key in this browser module.
const DESTINATION_LIBRARY_ID = 719372; // RAV MOVIES
const DESTINATION_NAME = 'RAV MOVIES';
const PAGE_SIZE = 25;
const REFRESH_MS = 10000;

export function mountTransferDashboard(root, supabase) {
  if (!root || !supabase || typeof supabase.rpc !== 'function') {
    throw new Error('An authenticated Studio root and Supabase client are required.');
  }

  const host = document.createElement('section');
  root.append(host);
  const shadow = host.attachShadow({ mode: 'open' });
  const style = document.createElement('style');
  style.textContent = [
    ':host{display:block;color:#171717;font:14px/1.45 Inter,system-ui,sans-serif}',
    '*{box-sizing:border-box}',
    'main{background:#f5f5f5;padding:20px;border-radius:14px}',
    'h2,h3,p{margin:0 0 12px}h2{font-size:25px;letter-spacing:-.4px}h3{font-size:16px}',
    '.muted,small{color:#666}.panel{background:#fff;border:1px solid #dedede;padding:16px;border-radius:12px;margin:14px 0}',
    '.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:10px}',
    '.metric{background:#fff;border:1px solid #dedede;padding:13px;border-radius:10px;min-width:0}',
    '.metric span{display:block;color:#666;font-size:12px}.metric strong{display:block;font-size:24px;margin-top:4px;overflow-wrap:anywhere}',
    '.controls{display:flex;flex-wrap:wrap;gap:9px;align-items:center;margin:10px 0}',
    'button,input,select{font:inherit;padding:9px 12px;border:1px solid #bdbdbd;border-radius:7px;max-width:100%}',
    'button{background:#171717;color:#fff;cursor:pointer}button.secondary{background:#fff;color:#171717}',
    'button.danger{background:#fff;color:#a21d1d;border-color:#d9b5b5}',
    'button:disabled{opacity:.42;cursor:not-allowed}',
    'input,select{background:#fff;color:#171717}input[type=checkbox]{width:17px;height:17px;accent-color:#171717}',
    'label{display:inline-flex;gap:7px;align-items:center}',
    '.scroll{overflow:auto}table{border-collapse:collapse;width:100%;min-width:680px}',
    'th,td{padding:10px;text-align:left;border-bottom:1px solid #ededed;vertical-align:middle}',
    'th{font-size:12px;color:#666;font-weight:600;background:#fafafa}td{font-size:13px}',
    '.notice{border-left:3px solid #333;padding:10px 12px;background:#ededed;border-radius:5px;margin:12px 0}',
    '.error{color:#a21d1d;white-space:pre-wrap}.success{color:#176b3a}',
    '.pill{display:inline-block;border:1px solid #ddd;background:#f4f4f4;border-radius:20px;padding:3px 8px;font-size:11px;white-space:nowrap}',
    '.progress{height:7px;background:#e7e7e7;border-radius:10px;overflow:hidden;min-width:90px}.progress i{display:block;height:100%;background:#222}',
    '.job-title{font-weight:600;white-space:normal;min-width:170px;max-width:280px}',
    '.row-actions{display:flex;gap:6px}.topline{display:flex;justify-content:space-between;gap:12px;align-items:flex-start;flex-wrap:wrap}',
    '.empty{padding:16px;color:#666;text-align:center}.hint{font-size:12px;color:#666;margin-top:8px}',
    '@media(max-width:640px){main{padding:12px}.panel{padding:12px}.metric strong{font-size:21px}.controls button{flex:1 1 auto}}'
  ].join('');
  shadow.append(style);

  const el = (tag, value, className) => {
    const node = document.createElement(tag);
    if (value !== undefined && value !== null) node.textContent = String(value);
    if (className) node.className = className;
    return node;
  };
  const button = (text, className) => {
    const node = el('button', text, className || '');
    node.type = 'button';
    return node;
  };
  const main = el('main');
  shadow.append(main);

  const header = el('div', null, 'topline');
  const heading = el('div');
  heading.append(el('h2', 'Upload Manager'), el('p', 'Telegram → Bunny Stream', 'muted'));
  const destination = el('div', DESTINATION_NAME + ' · Library ' + DESTINATION_LIBRARY_ID, 'pill');
  header.append(heading, destination);
  main.append(header);

  const notice = el('div', 'Connecting to the transfer service…', 'notice');
  notice.setAttribute('role', 'status');
  main.append(notice);
  const error = el('p', null, 'error');
  error.setAttribute('role', 'alert');
  main.append(error);
  const feedback = el('p', null, 'success');
  feedback.setAttribute('role', 'status');
  main.append(feedback);

  const stats = el('div', null, 'grid');
  main.append(stats);

  const settingsPanel = el('section', null, 'panel');
  settingsPanel.append(el('h3', 'Worker settings'));
  settingsPanel.append(el('p', 'Choose how many transfers can run at the same time and whether the queue should continue automatically.', 'muted'));
  const settingsControls = el('div', null, 'controls');
  const workerCount = el('select');
  workerCount.setAttribute('aria-label', 'Concurrent workers');
  for (let i = 1; i <= 10; i += 1) {
    const option = el('option', i + (i === 1 ? ' worker' : ' workers'));
    option.value = String(i);
    workerCount.append(option);
  }
  const continuousInput = el('input');
  continuousInput.type = 'checkbox';
  const continuousLabel = el('label', 'Continuous queue');
  continuousLabel.prepend(continuousInput);
  const saveSettings = button('Save settings');
  const start = button('Start transfers');
  const pause = button('Pause', 'secondary');
  const stop = button('Stop', 'danger');
  const refresh = button('Refresh', 'secondary');
  settingsControls.append(workerCount, continuousLabel, saveSettings, start, pause, stop, refresh);
  settingsPanel.append(settingsControls);
  settingsPanel.append(el('p', 'Queueing movies does not start uploads. Press Start when you are ready. Pause holds the queue; Stop stops new work and releases active jobs safely.', 'hint'));
  main.append(settingsPanel);

  const candidatePanel = el('section', null, 'panel');
  candidatePanel.append(el('h3', 'Telegram movie library'));
  candidatePanel.append(el('p', 'Find movies that have a Telegram source but do not yet have a Bunny video ID.', 'muted'));
  const candidateControls = el('div', null, 'controls');
  const search = el('input');
  search.placeholder = 'Search movie title';
  search.setAttribute('aria-label', 'Search movie title');
  const searchButton = button('Search');
  const selectPage = button('Select page', 'secondary');
  const queueSelected = button('Queue selected');
  const queueAll = button('Queue all eligible', 'secondary');
  const previous = button('Previous', 'secondary');
  const next = button('Next', 'secondary');
  const pageLabel = el('span', 'Page 1', 'muted');
  candidateControls.append(search, searchButton, selectPage, queueSelected, queueAll, previous, next, pageLabel);
  candidatePanel.append(candidateControls);
  const candidateSummary = el('p', 'Loading Telegram catalogue…', 'hint');
  candidatePanel.append(candidateSummary);
  const candidateRows = el('div', null, 'scroll');
  candidatePanel.append(candidateRows);
  main.append(candidatePanel);

  const jobPanel = el('section', null, 'panel');
  jobPanel.append(el('h3', 'Transfer queue'));
  const jobControls = el('div', null, 'controls');
  const statusFilter = el('select');
  statusFilter.setAttribute('aria-label', 'Filter transfer jobs');
  const statuses = ['all', 'queued', 'claimed', 'transferring', 'processing', 'verifying', 'needs_review', 'retry_wait', 'failed', 'completed', 'cancelled'];
  for (const status of statuses) {
    const option = el('option', status === 'all' ? 'All statuses' : status.replace(/_/g, ' '));
    option.value = status;
    statusFilter.append(option);
  }
  jobControls.append(statusFilter);
  jobPanel.append(jobControls);
  const jobRows = el('div', null, 'scroll');
  jobPanel.append(jobRows);
  main.append(jobPanel);

  const state = {
    disposed: false,
    busy: false,
    offset: 0,
    searchTerm: '',
    overview: null,
    readiness: null,
    candidates: [],
    selectedIds: new Set(),
    hasMore: false
  };

  const rpc = async (name, args) => {
    const result = await supabase.rpc(name, args || {});
    if (result.error) throw result.error;
    return result.data;
  };
  const formatBytes = value => {
    const bytes = Number(value || 0);
    if (!bytes) return '—';
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    let size = bytes;
    let unit = 0;
    while (size >= 1024 && unit < units.length - 1) {
      size /= 1024;
      unit += 1;
    }
    return size.toFixed(unit === 0 ? 0 : 1) + ' ' + units[unit];
  };
  const formatDate = value => {
    if (!value) return '—';
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString();
  };
  const progressPercent = job => {
    const total = Number(job.total_bytes || 0);
    if (!total) return 0;
    return Math.max(0, Math.min(100, Math.round(Number(job.transferred_bytes || 0) / total * 100)));
  };
  const displayStatus = job => {
    if (job.status === 'needs_review' && job.verified_at) return 'Bunny verified · app playback pending';
    return String(job.status || 'unknown').replace(/_/g, ' ');
  };
  const showFeedback = message => {
    feedback.textContent = message || '';
  };
  const showError = err => {
    error.textContent = err && err.message ? err.message : String(err || 'Operation failed.');
  };
  const setBusy = value => {
    state.busy = value;
    const hasOverview = Boolean(state.overview);
    for (const node of [workerCount, continuousInput, saveSettings, pause, stop, refresh, searchButton, selectPage, queueSelected, queueAll, previous, next, statusFilter]) {
      node.disabled = value || !hasOverview;
    }
    start.disabled = value || !hasOverview || !state.overview.start_enabled;
    saveSettings.disabled = value || !hasOverview || state.overview.settings.desired_state === 'running';
    pause.disabled = value || !hasOverview || state.overview.settings.desired_state !== 'running';
    stop.disabled = value || !hasOverview || state.overview.settings.desired_state === 'stopped';
    queueSelected.disabled = value || state.selectedIds.size === 0;
    previous.disabled = value || state.offset === 0;
    next.disabled = value || !state.hasMore;
    selectPage.disabled = value || !state.candidates.some(row => !row.already_queued);
    queueAll.disabled = value || !state.readiness || Number(state.readiness.telegram_without_bunny_id || 0) === 0;
  };
  const run = async action => {
    if (state.busy || state.disposed) return;
    setBusy(true);
    error.textContent = '';
    showFeedback('');
    try {
      await action();
    } catch (err) {
      if (!state.disposed) showError(err);
    } finally {
      if (!state.disposed) {
        setBusy(false);
      }
    }
  };

  const renderStats = () => {
    const overview = state.overview || {};
    const readiness = state.readiness || {};
    const counts = overview.job_counts || {};
    const values = [
      ['Registered movies', readiness.registered_movies],
      ['Telegram linked', readiness.telegram_linked],
      ['Without Bunny ID', readiness.telegram_without_bunny_id],
      ['Bunny IDs present', readiness.bunny_id_present],
      ['Queued', counts.queued || 0],
      ['Transferring', counts.transferring || 0],
      ['Bunny verified / review', counts.needs_review || 0],
      ['Live worker slots', overview.live_workers || 0]
    ];
    stats.replaceChildren();
    for (const item of values) {
      const metric = el('div', null, 'metric');
      metric.append(el('span', item[0]), el('strong', item[1] === undefined || item[1] === null ? '—' : Number(item[1]).toLocaleString()));
      stats.append(metric);
    }
  };

  const renderCandidates = () => {
    const table = el('table');
    const thead = el('thead');
    const headerRow = el('tr');
    for (const headingText of ['Select', 'Movie', 'Year', 'Queue status']) headerRow.append(el('th', headingText));
    thead.append(headerRow);
    const tbody = el('tbody');

    for (const movie of state.candidates) {
      const row = el('tr');
      const selectCell = el('td');
      const checkbox = el('input');
      checkbox.type = 'checkbox';
      checkbox.checked = state.selectedIds.has(movie.id);
      checkbox.disabled = Boolean(movie.already_queued);
      checkbox.setAttribute('aria-label', 'Select ' + movie.title);
      checkbox.addEventListener('change', () => {
        if (checkbox.checked) state.selectedIds.add(movie.id);
        else state.selectedIds.delete(movie.id);
        setBusy(false);
      });
      selectCell.append(checkbox);
      row.append(selectCell);
      row.append(el('td', movie.title, 'job-title'));
      row.append(el('td', movie.release_year || '—'));
      row.append(el('td', movie.already_queued ? 'Already queued' : 'Available'));
      tbody.append(row);
    }
    table.append(thead, tbody);
    candidateRows.replaceChildren(table);
    if (!state.candidates.length) candidateRows.append(el('div', 'No matching Telegram-linked movies.', 'empty'));
    candidateSummary.textContent = state.candidates.length + ' movies shown · ' + Number(state.readiness?.telegram_without_bunny_id || 0).toLocaleString() + ' without a Bunny ID in the catalogue.';
    pageLabel.textContent = 'Page ' + (Math.floor(state.offset / PAGE_SIZE) + 1);
  };

  const renderJobs = rows => {
    const table = el('table');
    const thead = el('thead');
    const headerRow = el('tr');
    for (const headingText of ['Movie', 'Status', 'Progress', 'Attempts', 'Updated', 'Details', 'Action']) {
      headerRow.append(el('th', headingText));
    }
    thead.append(headerRow);
    const tbody = el('tbody');

    for (const job of rows || []) {
      const row = el('tr');
      row.append(el('td', job.title, 'job-title'));
      row.append(el('td', displayStatus(job)));
      const percent = progressPercent(job);
      const progressCell = el('td');
      const progress = el('div', null, 'progress');
      const fill = el('i');
      fill.style.width = percent + '%';
      progress.append(fill);
      progressCell.append(progress, el('small', percent + '% · ' + formatBytes(job.transferred_bytes) + ' / ' + formatBytes(job.total_bytes)));
      row.append(progressCell);
      row.append(el('td', job.attempt_count || 0));
      row.append(el('td', formatDate(job.updated_at)));
      row.append(el('td', job.last_error || (job.verified_at ? 'Bunny copy verified; STRIMA playback not switched.' : '—')));
      const actionCell = el('td');
      if (job.can_retry === true) {
        const retry = button('Retry', 'secondary');
        retry.addEventListener('click', () => run(async () => {
          await rpc('strima_studio_transfer_retry', { p_job_id: job.id });
          showFeedback('Transfer queued for retry: ' + job.title);
          await load();
        }));
        actionCell.append(retry);
      } else {
        actionCell.append(el('span', '—', 'muted'));
      }
      row.append(actionCell);
      tbody.append(row);
    }

    table.append(thead, tbody);
    jobRows.replaceChildren(table);
    if (!rows || !rows.length) jobRows.append(el('div', 'No transfer jobs match this filter.', 'empty'));
  };

  async function load() {
    const results = await Promise.all([
      rpc('strima_studio_transfer_control', { p_action: 'overview', p_payload: {} }),
      rpc('strima_studio_transfer_readiness', {}),
      rpc('strima_studio_transfer_candidates', {
        p_limit: PAGE_SIZE,
        p_offset: state.offset,
        p_search: state.searchTerm || null
      }),
      rpc('strima_studio_transfer_jobs', {
        p_status: statusFilter.value === 'all' ? null : statusFilter.value,
        p_limit: 100,
        p_offset: 0
      })
    ]);
    if (state.disposed) return;
    state.overview = results[0];
    state.readiness = results[1];
    state.candidates = Array.isArray(results[2]) ? results[2] : [];
    state.hasMore = state.candidates.length === PAGE_SIZE;
    renderStats();
    renderCandidates();
    renderJobs(Array.isArray(results[3]) ? results[3] : []);
    const cfg = state.overview.settings || {};
    notice.textContent = 'Engine: ' + (cfg.desired_state || 'unknown') +
      ' · ' + Number(state.overview.live_workers || 0) + ' live worker slots' +
      ' · Destination: ' + DESTINATION_NAME +
      (state.overview.start_enabled ? ' · Ready to start' : ' · Waiting for a live worker or queued jobs');
    workerCount.value = String(cfg.worker_count || 5);
    continuousInput.checked = Boolean(cfg.continuous);
    setBusy(false);
  }

  refresh.addEventListener('click', () => run(load));
  saveSettings.addEventListener('click', () => run(async () => {
    await rpc('strima_studio_transfer_control', {
      p_action: 'configure',
      p_payload: { worker_count: Number(workerCount.value), continuous: continuousInput.checked }
    });
    showFeedback('Worker settings saved. Transfers have not been started.');
    await load();
  }));
  start.addEventListener('click', () => run(async () => {
    await rpc('strima_studio_transfer_control', { p_action: 'start', p_payload: {} });
    showFeedback('Transfer engine started.');
    await load();
  }));
  pause.addEventListener('click', () => run(async () => {
    await rpc('strima_studio_transfer_control', { p_action: 'pause', p_payload: {} });
    showFeedback('Transfer engine paused.');
    await load();
  }));
  stop.addEventListener('click', () => run(async () => {
    await rpc('strima_studio_transfer_control', { p_action: 'stop', p_payload: {} });
    showFeedback('Transfer engine stopped.');
    await load();
  }));
  searchButton.addEventListener('click', () => run(async () => {
    state.searchTerm = search.value.trim();
    state.offset = 0;
    await load();
  }));
  search.addEventListener('keydown', event => {
    if (event.key === 'Enter') {
      event.preventDefault();
      searchButton.click();
    }
  });
  selectPage.addEventListener('click', () => {
    for (const movie of state.candidates) {
      if (!movie.already_queued) state.selectedIds.add(movie.id);
    }
    renderCandidates();
    setBusy(false);
  });
  queueSelected.addEventListener('click', () => run(async () => {
    const ids = Array.from(state.selectedIds);
    if (!ids.length) return;
    const result = await rpc('strima_studio_transfer_queue_batch', {
      p_movie_ids: ids,
      p_library_id: DESTINATION_LIBRARY_ID,
      p_confirm_rights: false
    });
    state.selectedIds.clear();
    showFeedback(Number(result.queued || 0) + ' movie(s) added to the queue; ' +
      Number(result.skipped || 0) + ' skipped. Uploads have not started.');
    await load();
  }));
  queueAll.addEventListener('click', () => run(async () => {
    const count = Number(state.readiness?.telegram_without_bunny_id || 0);
    const confirmed = window.confirm(
      'Queue all ' + count + ' Telegram-linked movies without a Bunny ID into ' +
      DESTINATION_NAME + '? This only creates queue records. It does not start uploads.'
    );
    if (!confirmed) return;
    const result = await rpc('strima_studio_transfer_queue_all', {
      p_library_id: DESTINATION_LIBRARY_ID
    });
    showFeedback(Number(result.queued || 0) + ' movie(s) added to the queue. Press Start when ready.');
    await load();
  }));
  previous.addEventListener('click', () => run(async () => {
    state.offset = Math.max(0, state.offset - PAGE_SIZE);
    await load();
  }));
  next.addEventListener('click', () => run(async () => {
    state.offset += PAGE_SIZE;
    await load();
  }));
  statusFilter.addEventListener('change', () => run(load));

  const refreshTimer = window.setInterval(() => {
    if (!state.busy && !state.disposed) run(load);
  }, REFRESH_MS);

  run(load);
  return () => {
    state.disposed = true;
    window.clearInterval(refreshTimer);
    host.remove();
  };
}
