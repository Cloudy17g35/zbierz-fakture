"use strict";

const $ = (id) => document.getElementById(id);
let status = null;
let currentPage = 1;
let currentFilter = "unpaid";

async function api(path, options = {}) {
  const init = { method: options.method || "GET", headers: {} };
  if (options.body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(options.body);
  }
  const res = await fetch(path, init);
  let data = null;
  try { data = await res.json(); } catch (_) { /* puste ciało */ }
  if (!res.ok) {
    const err = new Error((data && data.detail) || `Błąd ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return data;
}

function formatMoney(amount, currency) {
  if (amount === null || amount === undefined) return "–";
  return new Intl.NumberFormat("pl-PL", { style: "currency", currency: currency || "PLN" }).format(amount);
}

function formatSums(sums) {
  const entries = Object.entries(sums || {});
  if (!entries.length) return formatMoney(0, "PLN");
  return entries.map(([cur, val]) => formatMoney(val, cur)).join(" + ");
}

function formatDate(iso) {
  if (!iso) return "";
  const [y, m, d] = iso.split("-");
  return `${d}.${m}.${y}`;
}

function formatNip(nip) {
  return nip && nip.length === 10 ? `${nip.slice(0, 3)}-${nip.slice(3, 6)}-${nip.slice(6, 8)}-${nip.slice(8)}` : nip || "";
}

function plDays(n) {
  return n === 1 ? "1 dzień" : `${n} dni`;
}

function plInvoices(n) {
  const mod10 = n % 10, mod100 = n % 100;
  if (n === 1) return "1 faktura zakupowa";
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return `${n} faktury zakupowe`;
  return `${n} faktur zakupowych`;
}

function dueLabel(row) {
  switch (row.status) {
    case "paid": return row.paidSource === "manual" ? "oznaczona jako zapłacona" : "zapłacona przy wystawieniu";
    case "loading": return "pobieram termin…";
    case "no_due_date": return row.dueDescription || "brak terminu na fakturze";
    default:
      if (row.daysLeft < 0) return `${plDays(-row.daysLeft)} po terminie`;
      if (row.daysLeft === 0) return "dziś";
      return `za ${plDays(row.daysLeft)}`;
  }
}

function cell(text, className) {
  const td = document.createElement("td");
  if (className) td.className = className;
  td.textContent = text;
  return td;
}

function markCell(row) {
  const td = document.createElement("td");
  if (row.paidSource === "invoice") {
    const note = document.createElement("span");
    note.className = "paid-note";
    note.textContent = "według faktury";
    td.append(note);
    return td;
  }
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "btn secondary mark-btn";
  const paid = row.status === "paid";
  btn.textContent = paid ? "Cofnij zapłatę" : "Oznacz zapłatę";
  btn.setAttribute("aria-label", paid
    ? `Cofnij oznaczenie zapłaty faktury ${row.invoiceNumber || ""}`
    : `Oznacz fakturę ${row.invoiceNumber || ""} jako zapłaconą`);
  btn.addEventListener("click", async () => {
    btn.disabled = true;
    try {
      await api(`/api/invoices/${encodeURIComponent(row.ksefNumber)}/paid`, { method: "POST", body: { paid: !paid } });
      await loadInvoices();
    } catch (err) {
      showMessage(err.message);
      btn.disabled = false;
    }
  });
  td.append(btn);
  return td;
}

const EMPTY_TEXT = {
  unpaid: "Wszystko zapłacone. Nie ma faktur czekających na zapłatę.",
  paid: "Nie ma jeszcze zapłaconych faktur.",
  all: "Brak faktur zakupowych z ostatnich 90 dni.",
};

function renderInvoices(data) {
  const tbody = $("rows");
  tbody.replaceChildren();
  for (const row of data.invoices) {
    const tr = document.createElement("tr");
    tr.className = row.status;

    const due = document.createElement("td");
    const dueDate = document.createElement("div");
    dueDate.className = "due-date";
    dueDate.textContent = row.dueDate ? formatDate(row.dueDate) : "–";
    const label = document.createElement("span");
    label.className = "due-label";
    label.textContent = dueLabel(row);
    due.append(dueDate, label);

    const seller = cell(row.sellerName || "", "seller");
    if (row.sellerNip) {
      const nip = document.createElement("span");
      nip.className = "seller-nip";
      nip.textContent = `NIP ${formatNip(row.sellerNip)}`;
      seller.append(nip);
    }
    if (row.bankAccounts && row.bankAccounts.length) {
      seller.title = `Rachunek: ${row.bankAccounts.join(", ")}`;
    }

    tr.append(
      cell(row.issueDate ? formatDate(row.issueDate) : "–", "issue-date"),
      due,
      seller,
      cell(row.invoiceNumber || ""),
      cell(formatMoney(row.grossAmount, row.currency), "num"),
      cell(row.ksefNumber || "", "ksef"),
      markCell(row),
    );
    tbody.append(tr);
  }

  currentPage = data.page;
  currentFilter = data.filter;
  $("empty").hidden = data.total > 0;
  $("empty").textContent = EMPTY_TEXT[data.filter];
  $("list-lead").textContent =
    `${plInvoices(data.counts.all)} z KSeF, do zapłaty: ${data.counts.unpaid}. Od najnowszych.`;
  for (const key of ["unpaid", "paid", "all"]) $(`count-${key}`).textContent = data.counts[key];
  for (const btn of document.querySelectorAll(".filter")) {
    btn.setAttribute("aria-pressed", String(btn.dataset.filter === data.filter));
  }
  $("pager").hidden = data.pageCount <= 1;
  $("page-info").textContent = `Strona ${data.page} z ${data.pageCount}`;
  $("prev-btn").disabled = data.page <= 1;
  $("next-btn").disabled = data.page >= data.pageCount;
  $("sum-overdue").textContent = formatSums(data.summary.overdue);
  $("sum-soon").textContent = formatSums(data.summary.soon);
  $("sum-soon-label").textContent = `Do ${formatDate(data.weekEnd).slice(0, 5)}`;
  $("sum-unpaid").textContent = formatSums(data.summary.unpaid);
  if (data.lastSync) {
    const t = new Date(data.lastSync);
    $("last-sync").textContent = `Ostatnie pobranie z KSeF: ${t.toLocaleString("pl-PL", { dateStyle: "short", timeStyle: "short" })}`;
  }
}

function showMessage(text) {
  const el = $("sync-message");
  el.textContent = text || "";
  el.hidden = !text;
}

async function loadInvoices(page = currentPage, filter = currentFilter) {
  const query = new URLSearchParams({ page: String(page), filter });
  renderInvoices(await api(`/api/invoices?${query}`));
}

for (const btn of document.querySelectorAll(".filter")) {
  btn.addEventListener("click", () => loadInvoices(1, btn.dataset.filter));
}

function showLogin() {
  $("view-list").hidden = true;
  $("view-login").hidden = false;
  const select = $("env");
  select.replaceChildren();
  for (const env of status.environments) {
    const opt = document.createElement("option");
    opt.value = env.id;
    opt.textContent = env.label;
    select.append(opt);
  }
  select.value = status.rememberedEnv || "prod";
  if (status.rememberedNip) $("nip").value = formatNip(status.rememberedNip);
  const saved = status.hasSavedToken;
  $("login-title").textContent = saved ? "Witaj ponownie" : "Połącz z KSeF";
  $("login-lead").textContent = saved
    ? "Token KSeF jest zapisany w pęku kluczy systemu. Wystarczy się połączyć."
    : "Robisz to raz. Token zapisze się w pęku kluczy systemu, a aplikacja sama odnowi sesję przy każdym uruchomieniu.";
  $("token").placeholder = saved ? "zapisany w pęku kluczy (zostaw puste)" : "";
  $("forget-btn").hidden = !saved;
  (status.rememberedNip ? (saved ? $("login-btn") : $("token")) : $("nip")).focus();
}

function showList() {
  $("view-login").hidden = true;
  $("view-list").hidden = false;
  $("top-nip").textContent = `NIP ${formatNip(status.nip)} · ${status.envLabel}`;
}

async function refreshStatus() {
  status = await api("/api/status");
  $("banner-demo").hidden = !status.demo;
}

$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const btn = $("login-btn");
  const errorEl = $("login-error");
  errorEl.hidden = true;
  btn.disabled = true;
  btn.textContent = "Łączę z KSeF…";
  try {
    const result = await api("/api/login", {
      method: "POST",
      body: {
        nip: $("nip").value,
        token: $("token").value,
        env: $("env").value,
        remember: $("remember").checked,
      },
    });
    $("token").value = "";
    await refreshStatus();
    showList();
    showMessage(result.message);
    await loadInvoices(1);
  } catch (err) {
    errorEl.textContent = err.message;
    errorEl.hidden = false;
  } finally {
    btn.disabled = false;
    btn.textContent = "Połącz i pobierz faktury";
  }
});

$("sync-btn").addEventListener("click", async () => {
  const btn = $("sync-btn");
  btn.disabled = true;
  try {
    const result = await api("/api/sync", { method: "POST" });
    showMessage(result.message || (result.newInvoices ? `Nowe faktury: ${result.newInvoices}.` : "Brak nowych faktur."));
    await loadInvoices();
  } catch (err) {
    if (err.status === 401) { await refreshStatus(); showLogin(); return; }
    showMessage(err.message);
  } finally {
    btn.disabled = false;
  }
});

$("prev-btn").addEventListener("click", () => loadInvoices(currentPage - 1));
$("next-btn").addEventListener("click", () => loadInvoices(currentPage + 1));

$("logout-btn").addEventListener("click", async () => {
  await api("/api/logout", { method: "POST", body: { forget: false } });
  await refreshStatus();
  showLogin();
});

$("forget-btn").addEventListener("click", async () => {
  await api("/api/logout", { method: "POST", body: { forget: true } });
  $("nip").value = "";
  await refreshStatus();
  showLogin();
});

(async function init() {
  try {
    await refreshStatus();
    if (!status.loggedIn && status.hasSavedToken && !status.autoLoginTried) {
      showLogin();
      const btn = $("login-btn");
      btn.disabled = true;
      btn.textContent = "Łączę z KSeF…";
      const result = await api("/api/auto-login", { method: "POST" });
      btn.disabled = false;
      btn.textContent = "Połącz i pobierz faktury";
      await refreshStatus();
      if (result.ok) showMessage(result.message);
      else if (result.message) { $("login-error").textContent = result.message; $("login-error").hidden = false; }
    }
    if (status.loggedIn) {
      showList();
      await loadInvoices(1, "unpaid");
    } else {
      showLogin();
    }
  } catch (err) {
    document.body.textContent = `Nie udało się uruchomić aplikacji: ${err.message}`;
  }
})();
