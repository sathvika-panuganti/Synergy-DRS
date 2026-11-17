const $ = (selector) => document.querySelector(selector);
const API = '/api';
const FAMILY_COLORS = {Structure: '#789575', DS: '#A8B99A', DRS: '#D18A43'};
const FAMILY_ORDER = ['Structure', 'DS', 'DRS'];
const SYNERGISTIC = 'SYNERGISTIC REACTION';
const METRIC_HELP = {
  mse_mean: 'MSE squares each prediction error before averaging. Lower is better.',
  rmse_mean: 'RMSE shows the size of prediction errors in score points. Large errors count more. Lower is better.',
  mae_mean: 'MAE is the average gap between predicted and measured scores. Lower is better.',
  r2_mean: 'R² shows how well the model explains differences in measured scores. Higher is better.',
  pearson_mean: 'Pearson shows how closely predicted and measured scores follow a straight-line pattern. Closer to 1 is better.',
  spearman_mean: 'Spearman shows how closely the predictions match the order of measured scores. Closer to 1 is better.',
};

let suggestions = [];
let recommendations = {synergistic: [], not_synergistic: []};

const escapeHtml = (value) => String(value).replace(/[&<>"']/g, char => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[char]));
const display = value => value == null || !Number.isFinite(Number(value)) ? 'N/A' : Number(value).toFixed(4);
const shorten = (value, limit = 28) => String(value).length > limit ? `${String(value).slice(0, limit - 1)}…` : String(value);
const drugLabel = (item, side) => item[`drug${side}_label`] || shorten(item[`drug${side}`]);
const predictionLabel = classification => classification === SYNERGISTIC ? 'Synergy predicted' : 'No synergy predicted';

async function requestJson(path, options, fallback) {
  let response, data;
  try {
    response = await fetch(`${API}/${path}`, options);
    data = await response.json();
  } catch (error) {
    if (error.name === 'AbortError') throw error;
    throw new Error(fallback, {cause: error});
  }
  if (!response.ok) {
    const message = response.status === 404 || response.status === 405 ? fallback : data?.error || fallback;
    const error = new Error(message);
    error.status = response.status;
    throw error;
  }
  return data;
}

function readPreference(key) {
  try { return localStorage.getItem(key); } catch { return null; }
}

function savePreference(key, value) {
  try { localStorage.setItem(key, value); } catch { /* The site also works without browser storage. */ }
}

$('#theme').addEventListener('click', () => {
  const dark = document.documentElement.dataset.theme !== 'dark';
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  savePreference('synergy-theme', dark ? 'dark' : 'light');
});
document.documentElement.dataset.theme = readPreference('synergy-theme') || 'light';

/* Optional accounts and prediction history. */
let currentUser = null;
let accountMode = 'signup';
let historyRequest;
const accountDialog = $('#account-dialog');
const accountPromptKey = 'synergy-account-prompt-seen';

const accountRequest = (path, options) =>
  requestJson(path, options, 'Account features are unavailable. Please try again.');

function showAccountError(box, error) {
  box.textContent = error.message;
  box.hidden = false;
}

function setAccountMode(mode) {
  accountMode = mode;
  const signup = mode === 'signup';
  $('#account-title').textContent = signup ? 'Create your account' : 'Log in';
  $('#account-intro').textContent = signup ? 'Create an account to save your predictions.' : 'Log in to see your saved predictions.';
  $('#account-submit').textContent = signup ? 'Create account' : 'Log in';
  $('#account-switch-copy').textContent = signup ? 'Already have an account?' : 'New to Synergy DRS?';
  $('#account-switch').textContent = signup ? 'Log in' : 'Create account';
  $('#account-password').autocomplete = signup ? 'new-password' : 'current-password';
  $('#account-password-hint').hidden = !signup;
  $('#account-skip').hidden = !signup;
  $('#account-error').hidden = true;
}

function openAccount(mode = 'signup') {
  $('#account-forms').hidden = false;
  $('#account-history').hidden = true;
  setAccountMode(mode);
  if (!accountDialog.open) accountDialog.showModal();
  savePreference(accountPromptKey, 'yes');
}

function updateAccountButton() {
  const button = $('#account-button');
  button.textContent = currentUser ? 'History' : 'Log in';
  button.setAttribute('aria-label', currentUser ? `Prediction history for ${currentUser.username}` : 'Log in or create an account');
}

async function loadAccount() {
  try {
    const {user} = await accountRequest('account');
    currentUser = currentUser || user;
    updateAccountButton();
  } catch (error) { console.error('Could not check account session.', error); }
  if (!currentUser && !accountDialog.open && !readPreference(accountPromptKey)) openAccount('signup');
}

async function showHistory() {
  const status = $('#history-status');
  const list = $('#history-list');
  $('#account-forms').hidden = true;
  $('#account-history').hidden = false;
  $('#account-title').textContent = 'Prediction history';
  $('#account-intro').textContent = `Saved to ${currentUser.username}'s account.`;
  $('#logout-error').hidden = true;
  status.textContent = 'Loading your predictions…';
  list.replaceChildren();
  accountDialog.showModal();

  historyRequest?.abort();
  historyRequest = new AbortController();
  const {signal} = historyRequest;
  try {
    const {history} = await accountRequest('history', {signal});
    if (signal.aborted) return;
    status.textContent = history.length
      ? 'Choose a saved prediction to fill in the form.'
      : 'No predictions saved yet.';
    list.innerHTML = history.map(({drug1, drug2, cell_line, created_at, score, classification}) => `
      <button class="history-item" type="button" data-drug1="${escapeHtml(drug1)}" data-drug2="${escapeHtml(drug2)}" data-cell-line="${escapeHtml(cell_line)}">
        <span><b>${escapeHtml(drug1)} + ${escapeHtml(drug2)}</b>
          <small>${escapeHtml(cell_line)} · ${new Date(created_at).toLocaleString()}</small></span>
        <strong>${display(score)}</strong><small>${predictionLabel(classification)}</small>
      </button>`).join('');
  } catch (error) {
    if (signal.aborted) return;
    if (error.status === 401) {
      currentUser = null;
      updateAccountButton();
      openAccount('login');
      showAccountError($('#account-error'), error);
      return;
    }
    status.textContent = error.message;
  }
}

$('#account-button').addEventListener('click', () => {
  if (currentUser) showHistory();
  else openAccount('login');
});
$('#account-close').addEventListener('click', () => accountDialog.close());
$('#account-skip').addEventListener('click', () => accountDialog.close());
accountDialog.addEventListener('close', () => {
  historyRequest?.abort();
  $('#history-list').replaceChildren();
  $('#account-password').value = '';
});
$('#account-switch').addEventListener('click', () => setAccountMode(accountMode === 'signup' ? 'login' : 'signup'));
$('#account-form').addEventListener('submit', async event => {
  event.preventDefault();
  const submit = $('#account-submit');
  const switchMode = $('#account-switch');
  const errorBox = $('#account-error');
  errorBox.hidden = true;
  submit.disabled = true;
  switchMode.disabled = true;
  submit.textContent = accountMode === 'signup' ? 'Creating account…' : 'Logging in…';
  try {
    const {user} = await accountRequest(accountMode, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        username: $('#account-username').value,
        password: $('#account-password').value,
      }),
    });
    currentUser = user;
    updateAccountButton();
    accountDialog.close();
  } catch (error) {
    showAccountError(errorBox, error);
  } finally {
    switchMode.disabled = false;
    submit.disabled = false;
    submit.textContent = accountMode === 'signup' ? 'Create account' : 'Log in';
  }
});
$('#account-logout').addEventListener('click', async event => {
  const button = event.currentTarget;
  const errorBox = $('#logout-error');
  button.disabled = true;
  errorBox.hidden = true;
  try {
    await accountRequest('logout', {method: 'POST'});
    currentUser = null;
    updateAccountButton();
    accountDialog.close();
  } catch (error) {
    showAccountError(errorBox, error);
  } finally {
    button.disabled = false;
  }
});
$('#history-list').addEventListener('click', event => {
  const item = event.target.closest('.history-item');
  if (!item) return;
  $('#drug1').value = item.dataset.drug1;
  $('#drug2').value = item.dataset.drug2;
  selectPredictionCellLine(item.dataset.cellLine);
  accountDialog.close();
  $('#drug1').focus({preventScroll: true});
  $('#predict-form').scrollIntoView({behavior: 'smooth', block: 'center'});
});
loadAccount();

/* ------------------------------------------------------------------ */
/* Options, suggestions, and pooled combination examples               */
/* ------------------------------------------------------------------ */

async function loadOptions() {
  const apply = data => {
    suggestions = data.suggestions || [];
    recommendations = data.recommendations || recommendations;
    if (!data.cell_lines?.length) throw new Error('No cell lines available');
    fillCellLines(data.cell_lines);
  };
  try {
    const response = await fetch(`${API}/options`);
    if (!response.ok) throw new Error('Options API is unavailable');
    apply(await response.json());
  } catch (error) {
    $('#cell-line').innerHTML = '<option value="">Could not load cell lines</option>';
    $('#explorer-cell-line').innerHTML = '<option value="">Could not load cell lines</option>';
    updateExplorerStatus('Could not load cell lines. Try reloading the page.', true);
    $('#recommendation-groups').innerHTML = '<p class="notice">Could not load examples. Try reloading the page.</p>';
    console.error(error);
    return;
  }
  bindSuggestions('drug1', 'suggestions1');
  bindSuggestions('drug2', 'suggestions2');
  bindRecommendations();
  renderRecommendations();
}

function fillCellLines(cellLines) {
  const options = '<option value="">Choose a cell line</option>' +
    cellLines.map(name => `<option>${escapeHtml(name)}</option>`).join('');
  const cell = $('#cell-line');
  const selected = cell.value;
  cell.innerHTML = options;
  if (selected) selectPredictionCellLine(selected);
  $('#explorer-cell-line').innerHTML = options;
  $('#explorer-form button[type="submit"]').disabled = false;
  $('#model-ready').hidden = false;
}

function selectPredictionCellLine(name) {
  const cell = $('#cell-line');
  if (![...cell.options].some(option => option.value === name)) cell.add(new Option(name));
  cell.value = name;
}

function bindSuggestions(inputId, boxId) {
  const input = document.getElementById(inputId), box = document.getElementById(boxId);
  input.addEventListener('input', () => {
    const query = input.value.trim().toLowerCase();
    const matches = suggestions.filter(item =>
      item.name.toLowerCase().includes(query) || (item.label || '').toLowerCase().includes(query)).slice(0, 6);
    box.innerHTML = query && matches.length ? matches.map(item =>
      `<button type="button" class="suggestion" data-name="${escapeHtml(item.name)}">${escapeHtml(item.label || shorten(item.name, 36))}<small>${escapeHtml(shorten(item.name, 44))}</small></button>`).join('') : '';
  });
  box.addEventListener('click', event => {
    const choice = event.target.closest('.suggestion');
    if (!choice) return;
    input.value = choice.dataset.name;
    box.innerHTML = '';
  });
}

function matchesQuery(item, query) {
  if (!query) return true;
  return [item.drug1, item.drug2, item.drug1_label, item.drug2_label, item.cell_line]
    .filter(Boolean).some(value => String(value).toLowerCase().includes(query));
}

function renderRecommendations() {
  const groups = $('#recommendation-groups');
  const query = ($('#recommendation-search')?.value || '').trim().toLowerCase();
  let shown = 0;
  const renderGroup = (key, title, style) => {
    const items = (recommendations[key] || []).filter(item => matchesQuery(item, query));
    shown += items.length;
    const buttons = items.map(item => {
      const index = (recommendations[key] || []).indexOf(item);
      return `<button type="button" class="recommendation" data-category="${key}" data-index="${index}" title="${escapeHtml(item.drug1)} + ${escapeHtml(item.drug2)} · ${escapeHtml(item.cell_line)}"><b>${escapeHtml(drugLabel(item, 1))} + ${escapeHtml(drugLabel(item, 2))}</b><small>Cell line: ${escapeHtml(item.cell_line)}</small></button>`;
    }).join('');
    return `<section class="recommendation-group ${style}"><h3>${title}</h3><div class="recommendation-list">${buttons || '<p class="notice">No examples found.</p>'}</div></section>`;
  };
  groups.innerHTML = renderGroup('synergistic', 'Synergy in lab tests', 'positive') +
    renderGroup('not_synergistic', 'No synergy in lab tests', 'negative');
  const total = (recommendations.synergistic || []).length + (recommendations.not_synergistic || []).length;
  const counter = $('#recommendation-count');
  if (counter) counter.textContent = `Showing ${shown} of ${total} examples`;
}

function bindRecommendations() {
  $('#recommendation-search')?.addEventListener('input', renderRecommendations);
  $('#recommendation-groups').addEventListener('click', event => {
    const button = event.target.closest('.recommendation');
    if (!button) return;
    const item = recommendations[button.dataset.category]?.[Number(button.dataset.index)];
    if (!item) return;
    $('#drug1').value = item.drug1;
    $('#drug2').value = item.drug2;
    $('#cell-line').value = item.cell_line;
    $('#predict-form').scrollIntoView({behavior: 'smooth', block: 'center'});
  });
}

/* ------------------------------------------------------------------ */
/* Combination Explorer                                                */
/* ------------------------------------------------------------------ */

function updateExplorerStatus(message, isError = false) {
  const status = $('#explorer-status');
  status.hidden = false;
  status.classList.toggle('error', isError);
  status.textContent = message;
}

$('#explorer-form').addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const cell = $('#explorer-cell-line');
  const limit = $('#explorer-limit');
  const button = form.querySelector('button[type="submit"]');
  if (button.disabled) return;

  const payload = {cell_line: cell.value, limit: Number(limit.value)};
  const results = $('#explorer-results');
  const rows = $('#explorer-rows');
  results.hidden = true;
  rows.replaceChildren();
  updateExplorerStatus('Ranking drug pairs…');
  for (const control of [cell, limit, button]) control.disabled = true;

  try {
    const data = await requestJson('rank-combinations', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    }, 'Could not rank drug pairs. Please try again.');
    if (!data.results?.length) {
      updateExplorerStatus('No drug pairs are available for this cell line.');
      return;
    }
    rows.innerHTML = data.results.map(pair => `<tr>
        <td>${escapeHtml(pair.rank)}</td>
        <td class="explorer-drug">${escapeHtml(pair.drug_1)}</td>
        <td class="explorer-drug">${escapeHtml(pair.drug_2)}</td>
        <td>${display(pair.predicted_synergy)}</td>
        <td><span class="explorer-badge ${pair.observed_in_data ? 'explorer-observed' : ''}">${pair.observed_in_data ? 'Yes' : 'No'}</span></td>
      </tr>`).join('');
    $('#explorer-context').textContent = `Showing ${data.returned_pairs} of ${data.total_pairs.toLocaleString()} pairs for ${data.cell_line}.`;
    $('#explorer-status').hidden = true;
    results.hidden = false;
    $('#explorer-context').focus();
  } catch (error) {
    updateExplorerStatus(error.message, true);
  } finally {
    for (const control of [cell, limit, button]) control.disabled = false;
  }
});

/* ------------------------------------------------------------------ */
/* Prediction                                                          */
/* ------------------------------------------------------------------ */

$('#predict-form').addEventListener('submit', async event => {
  event.preventDefault();
  const result = $('#prediction-result');
  const button = $('#predict-form button[type="submit"]');
  if (button.disabled) return;
  result.className = 'result';
  result.innerHTML = '<span class="spinner" aria-hidden="true"></span> Getting your prediction…';
  button.disabled = true;
  try {
    const payload = {
      drug1: $('#drug1').value,
      drug2: $('#drug2').value,
      cell_line: $('#cell-line').value,
    };
    await new Promise(resolve => setTimeout(resolve, 2000));
    const data = await requestJson('predict', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    }, 'Could not get a prediction. Please try again.');
    renderPrediction(result, data);
  } catch (error) {
    result.className = 'result error';
    result.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

function renderPrediction(result, data) {
  const synergistic = data.classification === SYNERGISTIC;
  const usedNameLookup = data.drug1_resolved || data.drug2_resolved;
  const families = data.family_scores || [];
  const warnings = (data.warnings || []).map(warning =>
    `<p class="notice">${escapeHtml(warning)}</p>`).join('');
  const cards = families.map(item => `
    <div class="model-score ${item.final ? 'final' : ''}" style="--family-color:${FAMILY_COLORS[item.family] || 'var(--accent)'}">
      <span class="model-score-name">${escapeHtml(item.family)}${item.final ? '<em>MAIN MODEL</em>' : ''}</span>
      <b>${display(item.score)}</b>
    </div>`).join('');
  result.innerHTML = `
    <div class="result-main">
      <div>
        <span class="eyebrow">PREDICTED SYNERGY SCORE</span>
        <div class="result-score">${display(data.score)}</div>
        <span class="result-unit">${escapeHtml(data.selected_model || data.model)}</span>
        <p class="result-model">Higher scores mean more predicted synergy.</p>
      </div>
      <span class="classification ${synergistic ? 'positive' : 'negative'}">${predictionLabel(data.classification)}</span>
    </div>
    <div class="result-details">
      <span><b>Drug 1</b>${escapeHtml(shorten(data.drug1_input || data.drug1_smiles, 40))}</span>
      <span><b>Drug 2</b>${escapeHtml(shorten(data.drug2_input || data.drug2_smiles, 40))}</span>
      <span><b>Cell line</b>${escapeHtml(data.cell_line)}</span>
    </div>
    ${warnings}
    <div class="model-comparison">
      <span class="eyebrow">SCORES BY MODEL</span>
      ${families.length ? `<div class="model-score-grid">${cards}</div>`
        : '<p class="notice">Scores from the other models are unavailable.</p>'}
    </div>
    ${usedNameLookup ? '<small class="result-model">PubChem matched the drug name to its chemical structure.</small>' : ''}`;
}

/* ------------------------------------------------------------------ */
/* SVG chart helpers                                                   */
/* ------------------------------------------------------------------ */

const svg = (width, height, label, body) =>
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="${escapeHtml(label)}">${body}</svg>`;

function axisTicks(minimum, maximum, toY, left, right, count = 5) {
  const step = (maximum - minimum) / (count - 1);
  return Array.from({length: count}, (unused, index) => {
    const value = minimum + step * index, y = toY(value);
    return `<line x1="${left}" y1="${y}" x2="${right}" y2="${y}" class="chart-gridline"/>` +
      `<text x="${left - 8}" y="${y + 4}" text-anchor="end" class="chart-tick">${Number(value.toPrecision(3))}</text>`;
  }).join('');
}

function legend(entries, x, y, width) {
  const slot = Math.min(112, width / entries.length);
  const start = x + (width - slot * entries.length) / 2;
  return entries.map(([name, color], index) =>
    `<g transform="translate(${start + index * slot} ${y})"><rect width="9" height="9" rx="1" fill="${color}"/><text x="13" y="8" class="chart-label-small">${escapeHtml(name)}</text></g>`).join('');
}

function watchChartWidths(charts) {
  if (typeof ResizeObserver === 'undefined') return;
  const widths = new Map();
  const observer = new ResizeObserver(entries => {
    for (const {target, contentRect} of entries) {
      const width = Math.floor(contentRect.width);
      if (width > 0 && width !== widths.get(target)) {
        widths.set(target, width);
        charts.get(target)();
      }
    }
  });
  for (const target of charts.keys()) {
    widths.set(target, target.clientWidth);
    observer.observe(target);
  }
}

/* ------------------------------------------------------------------ */
/* Evaluation dashboard                                                */
/* ------------------------------------------------------------------ */

function normaliseReportRow(row, report) {
  return {
    dataset: row.dataset,
    feature_family: row.feature_family,
    model: row.model,
    final: row.dataset === 'DrugComb' && row.model === report.final_model &&
      row.feature_family === report.final_family,
    mse_mean: row.MSE,
    rmse_mean: row.RMSE,
    mae_mean: row.MAE,
    r2_mean: row.R2,
    pearson_mean: row.Pearson,
    spearman_mean: row.Spearman,
    n_features: row.n_features,
  };
}

async function loadMetrics() {
  const response = await fetch(`${API}/dashboard`);
  if (!response.ok) throw new Error('Dashboard API unavailable');
  const {report} = await response.json();
  const rows = (report?.metrics || []).map(row => normaliseReportRow(row, report));
  renderSummaryCard(rows, report);
  renderComparisonTable(rows);
  if (report) renderResearchFigures(report);
  else document.querySelector('.figure-grid')?.remove();
}

function renderSummaryCard(rows, report) {
  const selected = rows.find(row => row.final);
  if (!selected) {
    $('#best-card').textContent = 'Model test results are unavailable.';
    return;
  }
  const comparisons = (report.paired_rmse || [])
    .filter(row => row.dataset === 'DrugComb' && row.model === selected.model)
    .map(row => `<li>${escapeHtml(selected.feature_family)} vs. ${escapeHtml(row.baseline)}:
      ${display(row.delta_rmse)} (95% confidence interval: ${display(row.ci_low)} to ${display(row.ci_high)})</li>`);
  $('#best-card').innerHTML = `<div class="best-icon">≋</div><div>
      <span class="eyebrow">PREDICTION MODEL · ${escapeHtml(selected.model)} / ${escapeHtml(selected.feature_family)}</span>
      <h3>DrugComb test score: ${display(selected.rmse_mean)} RMSE</h3>
      <small>RMSE measures prediction error. Lower is better.</small>
      ${comparisons.length ? `<details><summary>Compare errors on the same drug pairs</summary>
        <small>A negative difference means ${escapeHtml(selected.feature_family)} had a lower RMSE.</small>
        <ul>${comparisons.join('')}</ul>
      </details>` : ''}
    </div>`;
}

function renderComparisonTable(rows) {
  const datasets = [...new Set(rows.map(row => row.dataset))].sort();
  const models = [...new Set(rows.map(row => row.model))].sort();
  $('#dataset-filter').innerHTML = '<option value="all">All datasets</option>' +
    datasets.map(name => `<option value="${escapeHtml(name)}">${escapeHtml(name)}</option>`).join('');
  if (datasets.includes('DrugComb')) $('#dataset-filter').value = 'DrugComb';
  $('#model-filter').innerHTML = '<option value="all">All models</option>' +
    models.map(name => `<option value="${escapeHtml(name)}" ${name === 'XGBoost' ? 'selected' : ''}>${escapeHtml(name)}</option>`).join('');

  const familyRank = family => {
    const index = FAMILY_ORDER.indexOf(family);
    return index === -1 ? FAMILY_ORDER.length : index;
  };
  const draw = (refreshTable = true) => {
    const dataset = $('#dataset-filter').value || 'all', model = $('#model-filter').value || 'all';
    const metric = $('#metric-filter').value || 'rmse_mean';
    const selected = rows
      .filter(row => (dataset === 'all' || row.dataset === dataset) && (model === 'all' || row.model === model))
      .sort((a, b) => a.dataset.localeCompare(b.dataset) || a.model.localeCompare(b.model) ||
        familyRank(a.feature_family) - familyRank(b.feature_family));

    if (refreshTable) {
      $('#metrics-body').innerHTML = selected.map(row => `<tr class="${row.final ? 'final-row' : ''}">
        <td>${escapeHtml(row.dataset)}</td>
        <td>${escapeHtml(row.feature_family)}${row.final ? ' <span class="tag final">main model</span>' : ''}</td>
        <td>${escapeHtml(row.model)}</td>
        <td>${display(row.mse_mean)}</td><td>${display(row.rmse_mean)}</td><td>${display(row.mae_mean)}</td>
        <td>${display(row.r2_mean)}</td><td>${display(row.pearson_mean)}</td><td>${display(row.spearman_mean)}</td>
      </tr>`).join('') || '<tr><td colspan="9">No scores match these filters.</td></tr>';
      $('#row-count').textContent = `(${selected.length})`;
    }

    $('#comparison-chart').hidden = dataset === 'all';
    $('#chart-note').hidden = dataset !== 'all';
    $('#metric-help').textContent = METRIC_HELP[metric] || '';
    if (dataset === 'all') {
      $('#comparison-chart').innerHTML = '';
      return;
    }
    const values = selected.map(row => row[metric]).filter(Number.isFinite);
    if (!values.length) {
      $('#comparison-chart').innerHTML = '<p class="notice">No scores are available for this chart.</p>';
      return;
    }
    const width = $('#comparison-chart').clientWidth || 900;
    const metricLabel = $('#metric-filter').selectedOptions[0]?.textContent || metric;
    if (width < 660) {
      drawCompactComparison(width, selected, values, metric, metricLabel, dataset);
      return;
    }
    const height = 346, left = 103, right = 34, top = 27, bottom = 77;
    const plotWidth = width - left - right, plotHeight = height - top - bottom;
    let minimum = Math.min(0, ...values), maximum = Math.max(0, ...values);
    if (minimum === maximum) maximum = minimum + 1;
    const toY = value => top + (maximum - value) / (maximum - minimum) * plotHeight;
    const zeroY = toY(0);
    const slot = plotWidth / selected.length, barWidth = Math.min(46, slot * 0.64);
    const bars = selected.map((row, index) => {
      const value = row[metric];
      if (!Number.isFinite(value)) return '';
      const x = left + slot * index + (slot - barWidth) / 2, valueY = toY(value);
      const label = `${row.model} · ${row.feature_family}`;
      return `<g><title>${escapeHtml(`${label}: ${value.toFixed(4)}`)}</title>
        <rect x="${x}" y="${Math.min(zeroY, valueY)}" width="${barWidth}" height="${Math.max(1, Math.abs(zeroY - valueY))}" rx="4" fill="${FAMILY_COLORS[row.feature_family] || 'var(--accent)'}" ${row.final ? 'stroke="var(--text)" stroke-width="1.5"' : ''}/>
        ${selected.length <= 6 ? `<text x="${x + barWidth / 2}" y="${Math.min(zeroY, valueY) - 7}" text-anchor="middle" class="chart-value">${value.toFixed(2)}</text>` : ''}
        <text transform="translate(${x + barWidth / 2},${height - bottom + 16}) rotate(-24)" text-anchor="end" class="chart-label">${escapeHtml(label)}</text></g>`;
    }).join('');
    $('#comparison-chart').innerHTML = svg(width, height, `${metricLabel} scores for ${dataset}`,
      `<text transform="translate(16 ${top + plotHeight / 2}) rotate(-90)" text-anchor="middle" class="chart-axis-title">${escapeHtml(metricLabel)}</text>
       ${axisTicks(minimum, maximum, toY, left, width - right)}${bars}`);
  };
  $('#dataset-filter').addEventListener('change', draw);
  $('#model-filter').addEventListener('change', draw);
  $('#metric-filter').addEventListener('change', draw);
  draw();
  watchChartWidths(new Map([[$('#comparison-chart'), () => draw(false)]]));
}

function drawCompactComparison(width, selected, values, metric, metricLabel, dataset) {
  const left = 91, right = 20, top = 8, rowHeight = 34, bottom = 42;
  const height = top + selected.length * rowHeight + bottom;
  const plotHeight = height - top - bottom;
  const minimum = Math.min(0, ...values);
  const maximum = Math.max(0, ...values) || (minimum === 0 ? 1 : 0);
  const toX = value => left + (value - minimum) / (maximum - minimum) * (width - left - right);
  const zeroX = toX(0);
  const ticks = Array.from({length: 4}, (unused, index) => {
    const value = minimum + (maximum - minimum) * index / 3;
    const x = toX(value);
    return `<line x1="${x}" y1="${top}" x2="${x}" y2="${top + plotHeight}" class="chart-gridline"/>
      <text x="${x}" y="${top + plotHeight + 16}" text-anchor="middle" class="chart-tick">${Number(value.toPrecision(3))}</text>`;
  }).join('');
  const bars = selected.map((row, index) => {
    const value = row[metric];
    if (!Number.isFinite(value)) return '';
    const x = toX(value), y = top + index * rowHeight + rowHeight / 2;
    const label = `${row.model} · ${row.feature_family}`;
    return `<g><title>${escapeHtml(`${label}: ${value.toFixed(4)}`)}</title>
      <rect x="${Math.min(zeroX, x)}" y="${y - 7}" width="${Math.max(1, Math.abs(zeroX - x))}" height="14" rx="3" fill="${FAMILY_COLORS[row.feature_family] || 'var(--accent)'}" ${row.final ? 'stroke="var(--text)" stroke-width="1.5"' : ''}/>
      <text x="${left - 8}" y="${y - 1}" text-anchor="end" class="chart-label">
        <tspan x="${left - 8}">${escapeHtml(row.model)}</tspan>
        <tspan x="${left - 8}" dy="12">${escapeHtml(row.feature_family)}</tspan>
      </text></g>`;
  }).join('');
  $('#comparison-chart').innerHTML = svg(width, height, `${metricLabel} scores for ${dataset}`,
    `${ticks}${bars}
    <text x="${(left + width - right) / 2}" y="${height - 6}" text-anchor="middle" class="chart-axis-title">${escapeHtml(metricLabel)}</text>`);
}

/* ------------------------------------------------------------------ */
/* Research-style figures from the DRS model run                       */
/* ------------------------------------------------------------------ */

function renderResearchFigures(report) {
  const datasets = [...new Set(report.metrics.map(row => row.dataset))];
  const select = $('#family-dataset');
  select.innerHTML = datasets.map(name => `<option value="${escapeHtml(name)}">${escapeHtml(name)}</option>`).join('');
  const draw = () => {
    const dataset = select.value || datasets[0];
    drawFamilyChart(report, dataset);
    drawScatter(report, dataset);
    drawResiduals(report, dataset);
  };
  select.addEventListener('change', draw);
  draw();
  drawDatasetChart(report);
  const selectedDataset = () => select.value || datasets[0];
  watchChartWidths(new Map([
    [$('#family-chart'), () => drawFamilyChart(report, selectedDataset())],
    [$('#scatter-chart'), () => drawScatter(report, selectedDataset())],
    [$('#residual-chart'), () => drawResiduals(report, selectedDataset())],
    [$('#dataset-chart'), () => drawDatasetChart(report)],
  ]));
}

function drawFamilyChart(report, dataset) {
  const rows = FAMILY_ORDER
    .map(family => report.metrics.find(row => row.dataset === dataset && row.model === 'XGBoost' && row.feature_family === family))
    .filter(Boolean);
  if (!rows.length) return;
  const metrics = [['MAE', row => row.MAE], ['RMSE', row => row.RMSE], ['R²', row => row.R2]];
  const width = $('#family-chart').clientWidth || 480;
  const height = 260, left = 8, right = 8, top = width < 300 ? 46 : 20, bottom = 65;
  const plotWidth = width - left - right, plotHeight = height - top - bottom;
  const panelWidth = plotWidth / metrics.length;
  const panelGap = width < 360 ? 6 : 18;
  let body = '';
  metrics.forEach(([name, read], panelIndex) => {
    const values = rows.map(read).map(Number).filter(Number.isFinite);
    const maximum = Math.max(0, ...values) * 1.15 || 1;
    const minimum = Math.min(0, ...values);
    const panelLeft = left + panelWidth * panelIndex;
    const toY = value => top + (maximum - value) / (maximum - minimum) * plotHeight;
    const panelPlotWidth = panelWidth - panelGap, zeroY = toY(0);
    const slot = panelPlotWidth / rows.length, barWidth = Math.min(34, slot * 0.7);
    body += `<text x="${panelLeft + panelPlotWidth / 2}" y="${height - bottom + 24}" text-anchor="middle" class="chart-axis-title">${escapeHtml(name)}</text>`;
    body += `<line x1="${panelLeft}" y1="${zeroY}" x2="${panelLeft + panelPlotWidth}" y2="${zeroY}" class="chart-axis"/>`;
    rows.forEach((row, index) => {
      const value = Number(read(row));
      if (!Number.isFinite(value)) return;
      const x = panelLeft + slot * index + (slot - barWidth) / 2;
      const valueY = toY(value);
      const labelY = width < 300 ? top - 6 - 13 * index : Math.min(zeroY, valueY) - 5;
      body += `<g><title>${escapeHtml(`${row.feature_family} ${name}: ${value.toFixed(4)}`)}</title>
        <rect x="${x}" y="${Math.min(zeroY, valueY)}" width="${barWidth}" height="${Math.max(1, Math.abs(zeroY - valueY))}" rx="3" fill="${FAMILY_COLORS[row.feature_family]}"/>
        <text x="${x + barWidth / 2}" y="${labelY}" text-anchor="middle" class="chart-value">${value.toFixed(2)}</text></g>`;
    });
  });
  $('#family-chart').innerHTML = svg(width, height, `Structure, DS, and DRS test scores for ${dataset}`,
    `${body}${legend(FAMILY_ORDER.map(family => [family, FAMILY_COLORS[family]]), left, height - 20, plotWidth)}`);
}

function drawScatter(report, dataset) {
  const points = report.diagnostics?.[dataset]?.scatter || [];
  if (!points.length) {
    $('#scatter-chart').innerHTML = '<p class="notice">No test predictions are available.</p>';
    return;
  }
  const width = $('#scatter-chart').clientWidth || 480;
  const height = 302, left = 60, right = 22, top = 38, bottom = 55;
  const plotWidth = width - left - right, plotHeight = height - top - bottom;
  const all = points.flat();
  let minimum = Math.min(...all), maximum = Math.max(...all);
  const pad = (maximum - minimum) * 0.05 || 1;
  minimum -= pad; maximum += pad;
  const toX = value => left + (value - minimum) / (maximum - minimum) * plotWidth;
  const toY = value => top + (maximum - value) / (maximum - minimum) * plotHeight;
  const dots = points.map(([actual, predicted]) =>
    `<circle cx="${toX(actual).toFixed(1)}" cy="${toY(predicted).toFixed(1)}" r="2.4" fill="${FAMILY_COLORS[report.diagnostics[dataset].family]}" fill-opacity="0.38"/>`).join('');
  const xTicks = Array.from({length: 5}, (unused, index) => {
    const value = minimum + (maximum - minimum) * index / 4;
    return `<text x="${toX(value)}" y="${height - bottom + 20}" text-anchor="middle" class="chart-tick">${Number(value.toPrecision(3))}</text>`;
  }).join('');
  $('#scatter-chart').innerHTML = svg(width, height, `Measured and predicted synergy for ${dataset}`,
    `${axisTicks(minimum, maximum, toY, left, width - right)}
     <line x1="${toX(minimum)}" y1="${toY(minimum)}" x2="${toX(maximum)}" y2="${toY(maximum)}" class="chart-reference"/>
     ${dots}${xTicks}
     <text x="${left + plotWidth / 2}" y="${height - 8}" text-anchor="middle" class="chart-axis-title">Measured synergy score</text>
     <text transform="translate(14 ${top + plotHeight / 2}) rotate(-90)" text-anchor="middle" class="chart-axis-title">Predicted synergy score</text>
     ${width >= 440
       ? `<text x="${width - right}" y="19" text-anchor="end" class="chart-label-small">${points.length} test results · dashed line = exact match</text>`
       : `<text x="${left}" y="12" class="chart-label-small">${points.length} test results</text>
          <text x="${left}" y="26" class="chart-label-small">Dashed line: exact match</text>`}`);
}

function drawResiduals(report, dataset) {
  const residuals = report.diagnostics?.[dataset]?.residuals;
  if (!residuals?.counts?.length) {
    $('#residual-chart').innerHTML = '<p class="notice">No prediction errors are available to chart.</p>';
    return;
  }
  const {counts, edges, mean, std} = residuals;
  const width = $('#residual-chart').clientWidth || 900;
  const height = 310, left = 57, right = 22, top = 28, bottom = 54;
  const plotWidth = width - left - right, plotHeight = height - top - bottom;
  const maximum = Math.max(...counts) || 1;
  const toY = value => top + (maximum - value) / maximum * plotHeight;
  const toX = value => left + (value - edges[0]) / (edges[edges.length - 1] - edges[0]) * plotWidth;
  const barWidth = plotWidth / counts.length;
  const bars = counts.map((count, index) =>
    `<g><title>${escapeHtml(`${edges[index].toFixed(2)} to ${edges[index + 1].toFixed(2)}: ${count} test results`)}</title>
      <rect x="${(left + barWidth * index).toFixed(1)}" y="${toY(count).toFixed(1)}" width="${(barWidth - 1).toFixed(1)}" height="${(plotHeight + top - toY(count)).toFixed(1)}" fill="${FAMILY_COLORS[report.diagnostics[dataset].family]}" fill-opacity="0.75"/></g>`).join('');
  const zeroX = toX(0);
  const xTicks = Array.from({length: 5}, (unused, index) => {
    const value = edges[0] + (edges[edges.length - 1] - edges[0]) * index / 4;
    return `<text x="${toX(value)}" y="${height - bottom + 20}" text-anchor="middle" class="chart-tick">${Number(value.toPrecision(3))}</text>`;
  }).join('');
  $('#residual-chart').innerHTML = svg(width, height, `How often predictions were too low or too high for ${dataset}`,
    `${axisTicks(0, maximum, toY, left, width - right)}${bars}
     <line x1="${zeroX}" y1="${top}" x2="${zeroX}" y2="${top + plotHeight}" class="chart-reference"/>
     ${xTicks}
     <text x="${width < 300 ? width / 2 : left + plotWidth / 2}" y="${height - 8}" text-anchor="middle" class="chart-axis-title">Predicted score − measured score</text>
     <text transform="translate(14 ${top + plotHeight / 2}) rotate(-90)" text-anchor="middle" class="chart-axis-title">Number of test results</text>
     <text x="${width - right}" y="14" text-anchor="end" class="chart-label-small">Average error ${mean.toFixed(2)} · Spread ${std.toFixed(2)}</text>`);
}

function drawDatasetChart(report) {
  const datasets = [...new Set(report.metrics.map(row => row.dataset))]
    .sort((a, b) => Number(b === 'DrugComb') - Number(a === 'DrugComb') || a.localeCompare(b));
  const width = $('#dataset-chart').clientWidth || 900;
  const compact = width < 590;
  const height = 344, left = 61, right = 28, top = 26, bottom = compact ? 99 : 81;
  const plotWidth = width - left - right, plotHeight = height - top - bottom;
  const values = report.metrics.map(row => Number(row.R2)).filter(Number.isFinite);
  const maximum = Math.max(0.05, ...values) * 1.18;
  const minimum = Math.min(0, ...values);
  const toY = value => top + (maximum - value) / (maximum - minimum) * plotHeight;
  const slot = plotWidth / datasets.length, barWidth = Math.min(28, slot * 0.76 / FAMILY_ORDER.length);
  let body = '';
  datasets.forEach((dataset, datasetIndex) => {
    const base = left + slot * datasetIndex + (slot - barWidth * FAMILY_ORDER.length) / 2;
    FAMILY_ORDER.forEach((family, familyIndex) => {
      const row = report.metrics.find(item => item.dataset === dataset && item.model === 'XGBoost' && item.feature_family === family);
      const value = Number(row?.R2);
      if (!Number.isFinite(value)) return;
      const x = base + barWidth * familyIndex, valueY = toY(value), zeroY = toY(0);
      body += `<g><title>${escapeHtml(`${dataset} · ${family}: R² ${value.toFixed(4)}`)}</title>
        <rect x="${x}" y="${Math.min(zeroY, valueY)}" width="${barWidth - 2}" height="${Math.max(1, Math.abs(zeroY - valueY))}" rx="3" fill="${FAMILY_COLORS[family]}"/>
        ${barWidth >= 24 ? `<text x="${x + (barWidth - 2) / 2}" y="${Math.min(zeroY, valueY) - 6}" text-anchor="middle" class="chart-value">${value.toFixed(2)}</text>` : ''}</g>`;
    });
    const x = left + slot * datasetIndex + slot / 2, y = height - bottom + 16;
    const labelPosition = compact
      ? `transform="translate(${x} ${y}) rotate(-46)" text-anchor="end"`
      : `x="${x}" y="${y}" text-anchor="middle"`;
    body += `<text ${labelPosition} class="chart-label-small">${escapeHtml(dataset)}</text>`;
  });
  $('#dataset-chart').innerHTML = svg(width, height, 'R² test scores for Structure, DS, and DRS across datasets',
    `<text transform="translate(16 ${top + plotHeight / 2}) rotate(-90)" text-anchor="middle" class="chart-axis-title">R² test score</text>
     ${axisTicks(minimum, maximum, toY, left, width - right)}${body}
     ${legend(FAMILY_ORDER.map(family => [family, FAMILY_COLORS[family]]), left, height - 16, plotWidth)}`);
}

loadOptions();
loadMetrics().catch(error => {
  console.error(error);
  $('#best-card').textContent = 'Could not load model test results. Try reloading the page.';
  $('#metrics-body').innerHTML = '<tr><td colspan="9">Model scores are unavailable.</td></tr>';
});
