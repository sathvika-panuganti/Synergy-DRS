/* Uses the shared API, account state, autocomplete, and score labels from script.js. */
(() => {
  const form = $('#compare-form');
  const cardList = $('#compare-cards');
  const runStatus = $('#compare-status');
  const results = $('#compare-results');
  const resultCards = $('#compare-result-cards');
  const resultTable = $('#compare-result-table');
  const chart = $('#compare-chart');
  const sort = $('#compare-sort');
  const exportLink = $('#compare-export');
  const workbookButton = $('#compare-workbook');
  const exportStatus = $('#compare-export-status');
  const saveStatus = $('#compare-save-status');
  const savedList = $('#compare-saved');
  const savedStatus = $('#compare-saved-status');
  const savedEntries = $('#compare-saved-list');
  const fields = ['drug1', 'drug2', 'cell_line'];
  const snapshotFields = ['score', 'classification', 'model', 'feature_family', 'release_id',
    'drug1_smiles', 'drug2_smiles', 'drug1_resolved', 'drug2_resolved'];
  const cards = [];
  let cellOptions = [];
  let ready = false;
  let showResults = false;
  let run;
  let saveRequest;
  let detailRequest;
  let listRequest;
  let resultAccount;
  let saveKey;
  let saved = false;
  let openedSnapshot = false;
  let rerunRequired = false;
  let nextPage;
  let rateLimitUntil = 0;
  let rateLimitTimer;
  let referenceId;
  let workbookRequest;

  const accountId = () => currentUser?.id || 'guest';
  const accountHeaders = (id, key) => ({'X-Synergy-Account': id, ...(key && {'Idempotency-Key': key})});
  const retryKey = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
    byte => byte.toString(16).padStart(2, '0')).join('');
  const successes = () => cards.filter(card => card.status === 'success');
  const mixedReleases = completed => new Set(completed.map(card => card.result.release_id)).size > 1;
  const busy = () => !!(run || saveRequest || detailRequest);
  const limited = () => rateLimitUntil > Date.now();

  function fillCellOptions(card, selected) {
    const select = card.controls.cell_line;
    select.replaceChildren(new Option(cellOptions.length ? 'Choose a cell line' : 'Loading cell lines…', ''),
      ...cellOptions.map(({label, value}) => new Option(label, value)));
    if (selected && !cellOptions.some(({value}) => value === selected)) select.add(new Option(selected, selected));
    select.value = selected || '';
  }

  function addCard(snapshot) {
    const savedNumber = Number(/^card-([123])$/.exec(snapshot?.id)?.[1]);
    const used = new Set(cards.map(card => card.number));
    const number = savedNumber && !used.has(savedNumber) ? savedNumber : [1, 2, 3].find(value => !used.has(value));
    const id = `card-${number}`;
    const label = `Combination ${number}`;
    const element = document.createElement('fieldset');
    element.className = 'compare-card';
    element.dataset.comparisonId = id;
    const drugField = (name, label) => `<div class="compare-drug-field"><label>${label}
      <input id="compare-${id}-${name}" name="${name}" maxlength="1024" autocomplete="off" required>
      </label><div id="compare-${id}-${name}-suggestions" class="suggestions"></div></div>`;
    element.innerHTML = `<legend>${label}</legend>
      ${drugField('drug1', 'Drug 1 name or SMILES')}${drugField('drug2', 'Drug 2 name or SMILES')}
      <label>Cell line<select name="cell_line" required></select></label>
      <div class="compare-actions">
        <button type="button" class="text-button" data-card-action="swap" aria-label="Swap drugs in ${label}">Swap drugs</button>
        ${cards.length === 2 ? `<button type="button" class="text-button" data-card-action="remove" aria-label="Remove ${label}">Remove combination</button>` : ''}
      </div>`;
    cardList.append(element);
    const controls = Object.fromEntries(fields.map(name => [name, element.querySelector(`[name="${name}"]`)]));
    const card = {id, number, label, element, controls, status: snapshot ? 'success' : 'idle'};
    if (snapshot) {
      card.inputs = Object.fromEntries(fields.map(field => [field, snapshot[field]]));
      card.result = snapshot.result;
      controls.drug1.value = snapshot.drug1;
      controls.drug2.value = snapshot.drug2;
    }
    fillCellOptions(card, snapshot?.cell_line);
    cards.push(card);
    for (const name of ['drug1', 'drug2']) {
      const inputId = controls[name].id;
      bindSuggestions(inputId, `${inputId}-suggestions`, () => inputChanged(controls[name]));
    }
    return card;
  }

  function renderControls() {
    const completed = successes();
    const canSave = currentUser && resultAccount === accountId() && completed.length >= 2 &&
      !mixedReleases(completed) && !saved && !rerunRequired;
    $('#compare-submit').disabled = !ready || busy() || limited();
    $('#compare-submit').textContent = run ? 'Comparing…' : 'Compare Predictions';
    $('#compare-add').disabled = cards.length >= 3 || !!(saveRequest || detailRequest);
    $('#compare-cancel').hidden = !run;
    $('#compare-rate-status').hidden = !limited();
    updateExportLink(showResults && !busy());
    workbookButton.disabled = !showResults || busy() || !!workbookRequest;
    workbookButton.textContent = workbookRequest ? 'Preparing Excel…' : 'Export Excel';
    $('#compare-save').disabled = !canSave || busy() || limited();
    $('#compare-save').textContent = saveRequest ? 'Saving…' : 'Save Comparison';
    $('#compare-guest').hidden = accountId() !== 'guest';
    savedList.hidden = accountId() === 'guest';
    sort.disabled = completed.length < 2 || busy();
    for (const card of cards) card.element.disabled = !!(saveRequest || detailRequest);
    for (const button of savedEntries.querySelectorAll('button')) button.disabled = busy();
  }

  function invalidate(message = '') {
    const activeRun = run;
    run = null;
    activeRun?.controller.abort();
    showResults = false;
    resultAccount = null;
    referenceId = null;
    cancelWorkbookExport();
    saved = false;
    rerunRequired = false;
    saveKey = null;
    saveStatus.textContent = '';
    runStatus.textContent = message;
    for (const card of cards) Object.assign(card, {status: 'idle', result: null, error: '', key: null});
    render();
  }

  function inputChanged(input) {
    input.setCustomValidity('');
    if (showResults || run) invalidate('Inputs changed. Select Compare Predictions to update the results.');
  }

  function readInputs(card) {
    for (const field of fields) {
      const control = card.controls[field];
      control.setCustomValidity(control.value.trim() ? '' : 'Complete this field to compare predictions.');
    }
    return Object.fromEntries(fields.map(field => [field, card.controls[field].value.trim()]));
  }

  function sortedCards() {
    if (sort.value === 'original') return cards;
    const direction = sort.value === 'ascending' ? 1 : -1;
    const completed = successes().sort((left, right) => direction * (left.result.score - right.result.score));
    return completed.concat(cards.filter(card => card.status !== 'success'));
  }

  const statusText = card => ({queued: 'Waiting to run', loading: 'Predicting…', success: 'Prediction ready',
    cancelled: 'Cancelled', error: 'Failed'})[card.status] || 'Awaiting prediction';

  function resultDrugName(input, structure) {
    const match = suggestions.find(item => item.name === input || item.name === structure);
    return match?.label || shorten(input || '—', 48);
  }

  function renderResultCards(completed, highest, tied, sameCell) {
    const canReference = !busy() && sameCell && completed.length >= 2 && !mixedReleases(completed);
    const reference = canReference && (completed.find(card => card.id === referenceId) || completed[0]);
    if (reference) referenceId = reference.id;
    const note = $('#compare-reference');
    note.hidden = !reference;
    const active = document.activeElement;
    const focusId = active?.dataset.referenceId || active?.dataset.retryId;
    const focusAttribute = active?.dataset.referenceId ? 'data-reference-id' : 'data-retry-id';
    resultCards.innerHTML = sortedCards().map(card => {
      const data = card.result;
      const category = data ? interactionType(data.score) : '';
      const isHighest = data?.score === highest;
      const first = resultDrugName(card.inputs?.drug1, data?.drug1_smiles);
      const second = resultDrugName(card.inputs?.drug2, data?.drug2_smiles);
      const selected = reference && reference.id === card.id;
      const gap = data && reference ? Number((data.score - reference.result.score).toFixed(4)) : 0;
      const canRetry = ['error', 'cancelled'].includes(card.status);
      return `<article class="compare-result-card ${category}" aria-label="${card.label}" data-result-id="${card.id}"
        data-result-status="${card.status}"${isHighest ? ' data-highest-score' : ''}>
        <div class="compare-result-card-heading"><span>${card.label}</span>${isHighest ? `<span class="compare-highest">${tied ? 'Joint highest score' : 'Highest score'}</span>` : ''}</div>
        <div class="compare-card-pair">
          <h4 class="compare-pair"><span>${escapeHtml(first)} +</span>${escapeHtml(second)}</h4>
          <div class="compare-card-cell">${escapeHtml(card.inputs?.cell_line || '—')}</div>
        </div>
        ${data ? `<div class="compare-card-measure">
          <div><span class="compare-score-label">Predicted DRS score</span><strong class="compare-score">${display(data.score)}</strong></div>
          <span class="interaction-badge ${category}">${interactionLabel(data.score)}</span></div>` : `
          <p class="compare-card-status"><strong>${statusText(card)}</strong></p>
          ${card.error ? `<p class="compare-card-error">${escapeHtml(card.error)}</p>` : ''}`}
        ${canRetry ? `<button class="account-button" type="button" data-retry-id="${card.id}"
          aria-label="Retry ${card.label}"${busy() || limited() ? ' disabled' : ''}>Retry</button>` : ''}
        ${data && reference ? `<div class="compare-reference-row">
          ${selected ? '' : `<span class="compare-score-gap">${gap > 0 ? '+' : ''}${display(gap)} pts</span>`}
          <button class="account-button" type="button" data-reference-id="${card.id}" aria-pressed="${Boolean(selected)}"
            aria-label="${selected ? 'Reference pair' : 'Set as reference'} for ${card.label}">${selected ? 'Reference pair' : 'Set as reference'}</button>
          </div>` : ''}
      </article>`;
    }).join('');
    if (reference) note.textContent = `Score differences are relative to ${reference.label}.`;
    if (focusId) resultCards.querySelector(`[${focusAttribute}="${focusId}"]`)?.focus({preventScroll: true});
  }

  function renderTable(highest, tied) {
    const ordered = sortedCards();
    const text = value => value == null || value === '' ? '—' : escapeHtml(value);
    const row = (label, cell) => `<tr><th scope="row">${label}</th>${ordered.map(card => `<td>${cell(card)}</td>`).join('')}</tr>`;
    const head = ordered.map(card => {
      const isHighest = card.result?.score === highest;
      return `<th scope="col" data-result-id="${card.id}" data-result-status="${card.status}"${isHighest ? ' data-highest-score' : ''}>
        ${card.label}${isHighest ? `<span class="compare-highest">${tied ? 'Joint highest score' : 'Highest score'}</span>` : ''}</th>`;
    }).join('');
    resultTable.innerHTML = `<caption class="sr-only">Predictions by combination</caption>
      <thead><tr><th scope="col">Field</th>${head}</tr></thead><tbody>
      ${row('Status', card => `${statusText(card)}${card.error ? ` · ${escapeHtml(card.error)}` : ''}`)}
      ${row('Drug 1 input', card => text(card.inputs?.drug1))}
      ${row('Drug 2 input', card => text(card.inputs?.drug2))}
      ${row('Cell line', card => text(card.inputs?.cell_line))}
      ${row('Predicted DRS score', card => card.result ? `<strong>${display(card.result.score)}</strong>` : '—')}
      ${row('Website classification', card => card.result ? `<span class="interaction-badge ${interactionType(card.result.score)}">${interactionLabel(card.result.score)}</span>` : '—')}
      ${row('Classification', card => text(card.result?.classification))}
      ${row('Model', card => text(card.result?.model))}
      ${row('Feature family', card => text(card.result?.feature_family))}
      ${row('Model release', card => text(card.result?.release_id))}
      </tbody>`;
  }

  function renderChart(completed) {
    chart.hidden = !completed.length;
    if (chart.hidden) return;
    const values = completed.map(card => card.result.score);
    const min = Math.min(0, ...values);
    const max = Math.max(0, ...values);
    const position = score => min === max ? 225 : 205 + 160 * (score - min) / (max - min);
    const zero = position(0);
    const height = completed.length * 36 + 40;
    chart.innerHTML = `<svg viewBox="0 0 450 ${height}" role="img" aria-labelledby="compare-chart-title compare-chart-desc">
      <title id="compare-chart-title">Predicted DRS scores</title>
      <desc id="compare-chart-desc">Negative scores extend left of zero. Positive scores extend right. Exact scores are listed in the table.</desc>
      <line data-chart-baseline x1="${zero}" x2="${zero}" y1="23" y2="${height - 8}"/>
      <text x="${zero}" y="19" text-anchor="middle">0</text>
      ${completed.map((card, index) => {
        const score = card.result.score;
        const end = position(score);
        const y = 42 + index * 36;
        const shape = score === 0 ? `<circle data-chart-bar="${card.id}" cx="${zero}" cy="${y}" r="4"/>`
          : `<rect data-chart-bar="${card.id}" class="${score < 0 ? 'compare-negative antagonistic' : ''}"
          x="${Math.min(end, zero)}" y="${y - 8}" width="${Math.abs(end - zero)}" height="16" rx="2"/>`;
        return `<text x="12" y="${y + 5}">${card.label}</text>${shape}
          <text x="${end + (score < 0 ? -8 : 8)}" y="${y + 5}" text-anchor="${score < 0 ? 'end' : 'start'}">${display(score)}</text>`;
      }).join('')}</svg>`;
  }

  function render() {
    renderControls();
    results.hidden = !showResults;
    if (!showResults) return;
    const completed = successes();
    const highest = Math.max(...completed.map(card => card.result.score));
    const tied = completed.filter(card => card.result.score === highest).length > 1;
    const partial = $('#compare-partial');
    partial.hidden = !!run || completed.length >= 2;
    partial.textContent = 'A complete comparison needs at least two successful predictions. Retry a failed combination or update the inputs.';
    const cells = new Set(cards.map(card => card.inputs?.cell_line).filter(Boolean));
    const sameCell = cells.size === 1;
    $('#compare-cell-warning').hidden = cells.size < 2;
    const cellContext = $('#compare-cell-context');
    cellContext.hidden = cells.size === 0;
    cellContext.innerHTML = sameCell ? `<strong>Same cell line</strong>${escapeHtml([...cells][0])}` : '<strong>Different cell lines</strong>';
    const releaseWarning = $('#compare-release-warning');
    releaseWarning.hidden = !mixedReleases(completed) && !rerunRequired;
    releaseWarning.textContent = mixedReleases(completed)
      ? 'These results use different model releases. Run Compare Predictions again with one release before saving.'
      : 'Verification found a difference. Run Compare Predictions again before saving.';
    const hint = $('#compare-save-hint');
    hint.textContent = saved ? 'This snapshot is in your saved comparisons.' :
      currentUser && completed.length >= 2 && !mixedReleases(completed) && !rerunRequired
        ? `Saving verifies the ${completed.length} successful predictions and uses ${completed.length} more requests from the prediction limit.` : '';
    renderResultCards(completed, highest, tied, sameCell);
    renderTable(highest, tied);
    renderChart(sortedCards().filter(card => card.status === 'success'));
  }

  function requestError(error) {
    if (error.status !== 429) return error.message;
    const wait = error.retryAfter || 60;
    rateLimitUntil = Math.max(rateLimitUntil, Date.now() + wait * 1000);
    $('#compare-rate-status').textContent = 'The prediction request limit is active. Prediction and saving controls will become available when the wait ends.';
    clearTimeout(rateLimitTimer);
    rateLimitTimer = setTimeout(render, Math.max(0, rateLimitUntil - Date.now()) + 10);
    return `Prediction request limit reached. Try again in ${wait} ${wait === 1 ? 'second' : 'seconds'}.`;
  }

  function isRunning(job) {
    return run === job && accountId() === job.account;
  }

  function sessionChanged() {
    handleAccountChange('Your account changed. Refresh the page if needed, then run Compare Predictions again.');
  }

  async function predictCard(job, card) {
    card.status = 'loading';
    render();
    try {
      const data = await requestPrediction(card.inputs, {signal: job.controller.signal,
        headers: accountHeaders(job.account, card.key), saveHistory: false});
      if (!isRunning(job)) return;
      if (!Number.isFinite(data?.score) || data.feature_family !== 'DRS' ||
          !data.release_id || !data.model || !data.classification) {
        throw new Error('The prediction service returned an incomplete DRS result. Please try again.');
      }
      card.result = data;
      card.status = 'success';
      card.key = null;
    } catch (error) {
      if (!isRunning(job)) return;
      if (error.code === 'session_changed') {
        sessionChanged();
        return;
      }
      if (error.status === 429) job.paused = true;
      card.error = requestError(error);
      card.status = 'error';
    }
    runStatus.textContent = `${card.label}: ${statusText(card)}.`;
    render();
  }

  async function compare(targets) {
    if (!ready || busy() || limited()) return;
    const trigger = document.activeElement;
    const job = {controller: new AbortController(), account: accountId()};
    cancelWorkbookExport();
    run = job;
    resultAccount = job.account;
    showResults = true;
    saved = false;
    saveKey = null;
    saveStatus.textContent = '';
    for (const card of targets) Object.assign(card, {status: 'queued', result: null, error: '', key: card.key || retryKey()});
    runStatus.textContent = targets.length > 1 ? 'Comparing predictions…' : `Retrying ${targets[0].label}…`;
    let index = 0;
    const worker = async () => {
      while (isRunning(job) && !job.paused && index < targets.length) {
        await predictCard(job, targets[index++]);
      }
    };
    await Promise.allSettled([worker(), worker()]);
    if (!isRunning(job)) return;
    const paused = targets.filter(card => card.status === 'queued');
    for (const card of paused) {
      card.status = 'error';
      card.error = 'The prediction request limit paused this combination before sending it. Retry when the wait ends.';
    }
    run = null;
    runStatus.textContent = `${successes().length} of ${cards.length} predictions succeeded.` +
      (paused.length ? ' The request limit paused a combination. Retry it when the wait ends.' : '');
    render();
    if (trigger?.matches('#compare-submit, [data-retry-id]') &&
        [trigger, document.body].includes(document.activeElement)) $('#compare-results-title').focus();
  }

  form.addEventListener('input', event => {
    if (fields.includes(event.target.name)) inputChanged(event.target);
  });
  form.addEventListener('submit', event => {
    event.preventDefault();
    if (!ready || busy() || limited()) return;
    const inputs = cards.map(readInputs);
    if (!form.reportValidity()) return;
    cards.forEach((card, index) => Object.assign(card, {inputs: inputs[index], key: null}));
    rerunRequired = false;
    compare(cards);
  });
  $('#compare-add').addEventListener('click', () => {
    if (cards.length >= 3 || saveRequest || detailRequest) return;
    if (showResults) invalidate('Combination added. Run Compare Predictions for the updated inputs.');
    const card = addCard();
    renderControls();
    card.controls.drug1.focus();
  });
  document.addEventListener('synergy:add-to-comparison', ({detail: inputs}) => {
    if (saveRequest || detailRequest) {
      runStatus.textContent = 'Wait for the current comparison action to finish before adding another combination.';
      runStatus.focus();
      return;
    }
    const existing = cards.find(card => fields.every(field => card.controls[field].value.trim() === inputs[field]));
    if (existing) {
      runStatus.textContent = `These inputs are already in ${existing.label}.`;
      existing.controls.drug1.focus();
      return;
    }
    let target = cards.find(card => fields.every(field => !card.controls[field].value.trim()));
    if (!target && cards.length < 3) target = addCard();
    if (!target) {
      runStatus.textContent = 'All three comparison cards are in use. Clear a card or remove the optional combination to add another.';
      runStatus.focus();
      return;
    }
    target.controls.drug1.value = inputs.drug1;
    target.controls.drug2.value = inputs.drug2;
    fillCellOptions(target, inputs.cell_line);
    for (const field of fields) target.controls[field].setCustomValidity('');
    invalidate(`${target.label} filled from your prediction. Select Compare Predictions when ready.`);
    target.controls.drug1.focus();
  });
  cardList.addEventListener('click', event => {
    const button = event.target.closest('[data-card-action]');
    if (!button || saveRequest || detailRequest) return;
    const card = cards.find(item => item.element === button.closest('fieldset'));
    if (button.dataset.cardAction === 'remove') {
      if (cards.length <= 2) return;
      cards.splice(cards.indexOf(card), 1);
      card.element.remove();
      invalidate('Optional combination removed.');
      $('#compare-add').focus();
    } else {
      const {drug1, drug2} = card.controls;
      [drug1.value, drug2.value] = [drug2.value, drug1.value];
      drug1.setCustomValidity('');
      drug2.setCustomValidity('');
      card.element.querySelectorAll('.suggestions').forEach(box => box.replaceChildren());
      invalidate(`${card.label} drug order swapped.`);
    }
  });
  $('#compare-cancel').addEventListener('click', () => {
    if (!run) return;
    const job = run;
    run = null;
    job.controller.abort();
    for (const card of cards) {
      if (['queued', 'loading'].includes(card.status)) card.status = 'cancelled';
    }
    runStatus.textContent = 'Comparison cancelled. You can retry unfinished predictions.';
    render();
    $('#compare-submit').focus();
  });
  resultCards.addEventListener('click', event => {
    const reference = event.target.closest('[data-reference-id]');
    if (reference) {
      referenceId = reference.dataset.referenceId;
      render();
      return;
    }
    const id = event.target.closest('[data-retry-id]')?.dataset.retryId;
    const card = cards.find(item => item.id === id);
    if (card && ['error', 'cancelled'].includes(card.status)) compare([card]);
  });
  sort.addEventListener('change', render);

  function csvText(value) {
    if (typeof value === 'number') return String(value);
    let text = String(value ?? '');
    // Excel and other spreadsheets can treat even quoted values as formulas.
    if (/^[\s\p{Cf}]*[=+@-]|^[\t\r\n]/u.test(text.normalize('NFKC'))) text = `'${text}`;
    return /[,"\r\n]|^\s|\s$/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
  }

  function comparisonRows() {
    return sortedCards().map(card => {
      const data = card.result;
      return [card.label, card.inputs?.drug1, card.inputs?.drug2, card.inputs?.cell_line,
        data?.score, data && interactionLabel(data.score), data?.classification, data?.model,
        data?.feature_family, data?.release_id, statusText(card), card.error].map(value => value ?? null);
    });
  }

  function comparisonCsv() {
    const header = 'Combination,Drug 1,Drug 2,Cell line,DRS score,Website classification,Classification,Model,Feature family,Release ID,Status,Error';
    const rows = comparisonRows().map(row => row.map(csvText).join(','));
    // Excel uses the byte order mark to recognize UTF-8 when opening CSV directly.
    return new Blob(['\uFEFF', header, '\r\n', rows.join('\r\n'), '\r\n'], {type: 'text/csv;charset=utf-8'});
  }

  function cancelWorkbookExport() {
    workbookRequest?.abort();
    workbookRequest = null;
    exportStatus.textContent = '';
  }

  workbookButton.addEventListener('click', async () => {
    if (workbookButton.disabled) return;
    const controller = new AbortController();
    workbookRequest = controller;
    const timeout = setTimeout(() => controller.abort(), 120000);
    const rows = comparisonRows();
    renderControls();
    exportStatus.textContent = 'Preparing the Excel report…';
    try {
      const response = await fetch(`${API}/comparisons/export`, {method: 'POST', signal: controller.signal,
        headers: {'Content-Type': 'application/json'}, body: JSON.stringify({rows})});
      if (!response.ok) throw new Error('Excel export failed');
      const file = await response.blob();
      if (workbookRequest !== controller) return;
      const link = document.createElement('a');
      link.href = URL.createObjectURL(file);
      link.download = 'synergy-drs-comparison.xlsx';
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(link.href), 30000);
      exportStatus.textContent = '';
    } catch (error) {
      if (workbookRequest === controller) exportStatus.textContent = 'Could not prepare the Excel report. Please try again.';
    } finally {
      clearTimeout(timeout);
      if (workbookRequest === controller) {
        workbookRequest = null;
        renderControls();
      }
    }
  });

  function updateExportLink(available) {
    const previousUrl = exportLink.getAttribute('href');
    if (available) exportLink.href = URL.createObjectURL(comparisonCsv());
    else exportLink.removeAttribute('href');
    exportLink.setAttribute('aria-disabled', String(!available));
    // Keep a superseded URL alive long enough for the browser to finish taking the download.
    if (previousUrl) setTimeout(() => URL.revokeObjectURL(previousUrl), 30000);
  }

  $('#compare-save').addEventListener('click', async () => {
    if ($('#compare-save').disabled || busy()) return;
    const job = {controller: new AbortController(), account: accountId()};
    saveRequest = job;
    saveKey ||= retryKey();
    const completed = successes();
    const body = {release_id: completed[0].result.release_id, cards: completed.map(card => ({
      id: card.id, ...card.inputs, result: Object.fromEntries(snapshotFields
        .filter(field => Object.hasOwn(card.result, field)).map(field => [field, card.result[field]])),
    }))};
    saveStatus.textContent = 'Verifying predictions and saving the comparison…';
    render();
    try {
      await requestJson('comparisons', {method: 'POST', body: JSON.stringify(body), signal: job.controller.signal,
        headers: {'Content-Type': 'application/json', ...accountHeaders(job.account, saveKey)}}, 'Could not save the comparison.');
      if (saveRequest !== job || accountId() !== job.account) return;
      saved = true;
      saveStatus.textContent = 'Comparison saved.';
      if (savedList.open) loadSaved();
    } catch (error) {
      if (saveRequest !== job || accountId() !== job.account) return;
      if (error.code === 'session_changed' || error.status === 401) {
        sessionChanged();
        return;
      }
      rerunRequired = error.status === 409;
      saveStatus.textContent = requestError(error);
    } finally {
      if (saveRequest === job) {
        saveRequest = null;
        render();
      }
    }
  });

  async function loadSaved(before) {
    listRequest?.controller.abort();
    const job = {controller: new AbortController(), account: accountId()};
    if (job.account === 'guest') return;
    listRequest = job;
    if (!before) savedEntries.replaceChildren();
    savedStatus.textContent = 'Loading saved comparisons…';
    $('#compare-saved-more').hidden = true;
    $('#compare-saved-reload').hidden = true;
    try {
      const path = before ? `comparisons?before=${encodeURIComponent(before)}` : 'comparisons';
      const {comparisons, next_before} = await requestJson(path, {signal: job.controller.signal,
        headers: accountHeaders(job.account)}, 'Could not load saved comparisons.');
      if (listRequest !== job || accountId() !== job.account) return;
      for (const item of comparisons) {
        const entry = document.createElement('li');
        const note = document.createElement('p');
        const title = document.createElement('strong');
        title.textContent = item.cards.map(card => `${card.drug1} + ${card.drug2}`).join(' · ');
        note.append(title, document.createElement('br'), `${new Date(item.created_at).toLocaleString()} · ${item.release_id}`);
        const button = document.createElement('button');
        button.textContent = 'Reopen';
        button.type = 'button';
        button.className = 'account-button';
        button.dataset.openComparison = item.id;
        button.setAttribute('aria-label', `Reopen comparison ${item.id}`);
        entry.append(note, button);
        savedEntries.append(entry);
      }
      nextPage = next_before;
      $('#compare-saved-more').hidden = !nextPage;
      savedStatus.textContent = savedEntries.children.length ? '' : 'No saved comparisons yet.';
      renderControls();
    } catch (error) {
      if (listRequest !== job || accountId() !== job.account) return;
      if (error.code === 'session_changed' || error.status === 401) {
        sessionChanged();
        return;
      }
      savedStatus.textContent = error.message;
      $('#compare-saved-reload').hidden = false;
    } finally {
      if (listRequest === job) listRequest = null;
    }
  }

  savedEntries.addEventListener('click', async event => {
    const id = event.target.closest('[data-open-comparison]')?.dataset.openComparison;
    if (!id || !currentUser || busy()) return;
    const job = {controller: new AbortController(), account: accountId()};
    detailRequest = job;
    savedStatus.textContent = 'Opening saved comparison…';
    renderControls();
    try {
      const {comparison} = await requestJson(`comparisons/${encodeURIComponent(id)}`, {signal: job.controller.signal,
        headers: accountHeaders(job.account)}, 'Could not open the saved comparison.');
      if (detailRequest !== job || accountId() !== job.account) return;
      invalidate();
      cards.splice(0);
      cardList.replaceChildren();
      for (const card of comparison.cards) addCard(card);
      showResults = true;
      resultAccount = job.account;
      saved = true;
      openedSnapshot = true;
      sort.value = 'original';
      runStatus.textContent = 'Saved comparison opened.';
      savedStatus.textContent = '';
      render();
      $('#compare-results-title').focus();
    } catch (error) {
      if (detailRequest !== job || accountId() !== job.account) return;
      if (error.code === 'session_changed' || error.status === 401) {
        sessionChanged();
        return;
      }
      savedStatus.textContent = error.message;
    } finally {
      if (detailRequest === job) {
        detailRequest = null;
        render();
      }
    }
  });

  function handleAccountChange(message) {
    for (const job of [saveRequest, detailRequest, listRequest]) job?.controller.abort();
    saveRequest = detailRequest = listRequest = null;
    savedList.open = false;
    savedEntries.replaceChildren();
    savedStatus.textContent = '';
    nextPage = null;
    $('#compare-saved-more').hidden = true;
    $('#compare-saved-reload').hidden = true;
    if (openedSnapshot) {
      openedSnapshot = false;
      cards.splice(0);
      cardList.replaceChildren();
      addCard();
      addCard();
    }
    invalidate(message);
  }

  savedList.addEventListener('toggle', () => { if (savedList.open && currentUser) loadSaved(); });
  $('#compare-saved-reload').addEventListener('click', () => loadSaved());
  $('#compare-saved-more').addEventListener('click', () => { if (nextPage && !listRequest) loadSaved(nextPage); });
  $('#compare-login').addEventListener('click', () => openAccount('login'));
  document.addEventListener('synergy:account-change', () => handleAccountChange(openedSnapshot
    ? 'Account changed. The previous account’s saved snapshot was closed.' : showResults || busy()
      ? 'Account changed. Run Compare Predictions again with these inputs.' : ''));

  addCard();
  addCard();
  renderControls();
  Promise.all([comparisonInputsReady, accountReady]).then(([options]) => {
    cellOptions = options.filter(({value}) => value);
    ready = cellOptions.length > 0;
    for (const card of cards) fillCellOptions(card, card.controls.cell_line.value);
    if (!ready) {
      for (const card of cards) card.controls.cell_line.options[0].textContent = 'Cell lines unavailable';
      runStatus.textContent = 'Could not load supported cell lines. Reload the page to try again.';
    }
    renderControls();
  });
})();
