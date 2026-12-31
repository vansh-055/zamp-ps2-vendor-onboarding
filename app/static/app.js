// Small helpers. The pages work without a build step or any library.

// Selects marked data-submit send their form when changed.
document.querySelectorAll('[data-submit]').forEach(function (element) {
  element.addEventListener('change', function () { element.form.submit(); });
});

// Forms marked data-once cannot be sent twice by a double click. The server checks too.
document.querySelectorAll('form[data-once]').forEach(function (element) {
  element.addEventListener('submit', function () {
    var button = element.querySelector('button');
    setTimeout(function () { button.disabled = true; button.textContent = 'Please wait'; }, 0);
  });
});

// "Text the OCR saw" is fetched only when someone opens it, and shown as plain text.
document.querySelectorAll('details[data-text]').forEach(function (element) {
  element.addEventListener('toggle', function () {
    var box = element.querySelector('pre');
    if (!element.open || box.textContent) { return; }
    box.textContent = 'Reading...';
    fetch(element.dataset.text)
      .then(function (response) {
        if (!response.ok) { throw new Error(response.status); }
        return response.text();
      })
      .then(function (text) { box.textContent = text; })
      .catch(function () { box.textContent = 'The text could not be loaded.'; });
  });
});

// Pages showing something in progress reload themselves.
var refresh = document.querySelector('[data-refresh]');
if (refresh) {
  setTimeout(function () { location.reload(); }, Number(refresh.dataset.refresh) * 1000);
}

// ---------- what is waiting for review ----------

var badge = document.querySelector('[data-count]');
var pageTitle = document.title;

function showCount(total) {
  badge.textContent = total;
  badge.hidden = total === 0;
  document.title = total ? '(' + total + ') ' + pageTitle : pageTitle;
}

function checkWaiting() {
  fetch('/notifications')
    .then(function (response) { return response.json(); })
    .then(function (counts) {
      badge.title = counts.emails + ' to review, ' + counts.holds + ' with holds';
      showCount(counts.emails + counts.holds);
    })
    .catch(function () {})  // logged out or offline: keep what is shown
    .then(function () { setTimeout(checkWaiting, 5000); });
}

if (badge) {
  showCount(Number(badge.dataset.count));
  setTimeout(checkWaiting, 5000);
}

// ---------- the live run page ----------

var progress = document.getElementById('progress');

function isRunning() {
  return progress.querySelector('[data-run-state]').dataset.runState === 'running';
}

function update() {
  fetch(progress.dataset.url)
    .then(function (response) {
      if (!response.ok) { throw new Error(response.status); }
      return response.text();
    })
    .then(function (html) {
      var seen = new Set();
      progress.querySelectorAll('[data-key]').forEach(function (e) { seen.add(e.dataset.key); });
      // The server already escaped everything; parsing does not run any script.
      var page = new DOMParser().parseFromString(html, 'text/html');
      progress.replaceChildren.apply(progress, Array.from(page.body.children));
      progress.querySelectorAll('[data-key]').forEach(function (e) {
        if (!seen.has(e.dataset.key)) { e.classList.add('new'); }
      });
      if (isRunning()) { setTimeout(update, 1000); }
    })
    .catch(function () { setTimeout(update, 3000); });
}

if (progress && isRunning()) { setTimeout(update, 500); }

// ---------- the vendor form ----------

var form = document.getElementById('vendor-form');

var STATE_TEXT = {
  fix: 'Required',
  condition: 'Can follow later (approved with a condition)',
  optional: 'Only if it applies',
  extra: 'Not asked for by this organisation'
};

function setVisible(element, visible) {
  element.hidden = !visible;
  element.querySelectorAll('input, select, textarea').forEach(function (input) {
    input.disabled = !visible;
  });
}

function showForCompanyType() {
  var proprietor = form.elements.company_type.value === 'proprietorship';
  form.querySelectorAll('[data-show="proprietorship"]').forEach(function (e) { setVisible(e, proprietor); });
  form.querySelectorAll('[data-hide="proprietorship"]').forEach(function (e) { setVisible(e, !proprietor); });
}

// The server decides which documents are needed, with the same rules as the checks.
function updateDocumentList() {
  var query = new URLSearchParams({ org: form.dataset.org });
  ['company_type', 'role', 'category'].forEach(function (name) {
    query.set(name, form.elements[name].value);
  });
  ['msme', 'handles_data', 'no_gst'].forEach(function (name) {
    var box = form.elements[name];
    query.set(name, box && box.checked ? 'true' : 'false');
  });
  fetch('/api/requirements?' + query)
    .then(function (response) { return response.json(); })
    .then(function (needed) {
      form.querySelectorAll('[data-slot]').forEach(function (row) {
        var rule = needed[row.dataset.slot];
        var state = rule ? rule.state : (row.hasAttribute('data-attached') ? 'extra' : '');
        setVisible(row, state !== '');
        row.querySelector('[data-state]').textContent = STATE_TEXT[state] || '';
      });
    });
}

if (form) {
  form.addEventListener('change', function (event) {
    if (['company_type', 'role', 'category', 'msme', 'handles_data', 'no_gst'].indexOf(event.target.name) >= 0) {
      showForCompanyType();
      updateDocumentList();
    }
  });
  showForCompanyType();
  var addOwner = form.querySelector('[data-add-owner]');  // absent if owners are not asked
  if (addOwner) addOwner.addEventListener('click', function () {
    var rows = form.querySelector('[data-owners]');
    var copy = rows.lastElementChild.cloneNode(true);
    copy.querySelectorAll('input').forEach(function (input) { input.value = ''; });
    rows.appendChild(copy);
    copy.querySelector('input').focus();
  });
}

// Quick format hints while the vendor types. They only say that a box looks wrong, not what the
// right shape is, and the server checks everything again when the form is sent.
var LOOKS_RIGHT = {
  pan: [/^[A-Z]{5}[0-9]{4}[A-Z]$/, 'This does not look like a valid PAN.'],
  gstin: [/^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]Z[0-9A-Z]$/, 'This does not look like a valid GSTIN.'],
  ifsc: [/^[A-Z]{4}0[A-Z0-9]{6}$/, 'This does not look like a valid IFSC.'],
  account_number: [/^[0-9]{6,20}$/, 'This does not look like a valid account number.'],
  contact_email: [/^[^\s@]+@[^\s@]+\.[^\s@]+$/, 'This does not look like a valid email address.']
};

function checkLooks(input) {
  var rule = LOOKS_RIGHT[input.name];
  var value = input.value.replace(/[\s-]/g, '').toUpperCase();
  if (input.name === 'contact_email') value = input.value.trim();
  var note = input.parentNode.querySelector('.live-error');
  var wrong = value !== '' && !rule[0].test(value);
  if (wrong && !note) {
    note = document.createElement('span');
    note.className = 'error live-error';
    note.setAttribute('role', 'status');
    input.parentNode.appendChild(note);
  }
  if (note) note.textContent = wrong ? rule[1] : '';
  if (wrong) input.setAttribute('aria-invalid', 'true'); else input.removeAttribute('aria-invalid');
}

if (form) {
  Object.keys(LOOKS_RIGHT).forEach(function (name) {
    var input = form.elements[name];
    if (!input) return;
    input.addEventListener('blur', function () { checkLooks(input); });
    input.addEventListener('input', function () { if (input.getAttribute('aria-invalid')) checkLooks(input); });
  });
}
