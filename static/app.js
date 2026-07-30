/* Receipt → Spreadsheet frontend.
 * Plain JS, no framework. State lives on the server (per-session cookie);
 * this file fetches rows + summary, renders the ledger table and two SVG
 * bar charts, and wires the events. Charts are single-series, so identity
 * comes from the axis labels — no legend needed.
 */
"use strict";

const $ = (sel) => document.querySelector(sel);

const dropzone = $("#dropzone");
const fileInput = $("#file-input");
const message = $("#message");
const tooltip = $("#tooltip");
const rowsBody = $("#rows");

let CATEGORIES = ["Other"];
let editingId = null;
let expandedId = null;

// ---------- helpers ----------

function filters() {
  const params = new URLSearchParams();
  if ($("#filter-vendor").value.trim()) params.set("vendor", $("#filter-vendor").value.trim());
  if ($("#filter-from").value) params.set("date_from", $("#filter-from").value);
  if ($("#filter-to").value) params.set("date_to", $("#filter-to").value);
  return params;
}

function showMessage(text, kind) {
  message.textContent = text;
  message.className = kind;
  message.hidden = false;
  if (kind === "ok") setTimeout(() => { message.hidden = true; }, 6000);
}

const money = (v) => (v == null ? "—" : `$${v.toFixed(2)}`);

// Escapes quotes too, so it's safe inside attribute values (value="...")
// as well as element text — OCR output is untrusted input like any other.
function escapeHtml(text) {
  return String(text ?? "")
    .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;").replaceAll("'", "&#39;");
}

async function api(path, options) {
  const res = await fetch(path, options);
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `Request failed (${res.status})`);
  }
  return res.json();
}

// ---------- table ----------

function render(rows) {
  rowsBody.innerHTML = "";
  for (const row of rows) {
    rowsBody.appendChild(renderRow(row));
    if (expandedId === row.id && row.raw_text) {
      const raw = document.createElement("tr");
      raw.className = "raw-row";
      raw.innerHTML = `<td colspan="5">${escapeHtml(row.raw_text)}</td>`;
      rowsBody.appendChild(raw);
    }
  }

  const total = rows.reduce((sum, r) => sum + (r.total ?? 0), 0);
  $("#row-count").textContent = `${rows.length} receipt${rows.length === 1 ? "" : "s"}`;
  $("#sum").textContent = money(total);

  const anyFilter = filters().size > 0;
  $("#table-section").hidden = rows.length === 0 && !anyFilter;
  $("#empty-state").hidden = rows.length > 0 || anyFilter;
}

function categorySelect(selected) {
  return `<select name="category">${CATEGORIES.map(
    (c) => `<option ${c === selected ? "selected" : ""}>${c}</option>`
  ).join("")}</select>`;
}

function renderRow(row) {
  const tr = document.createElement("tr");
  tr.dataset.id = row.id;
  tr.className = "data-row";

  if (editingId === row.id) {
    tr.innerHTML = `
      <td><input type="date" name="date" value="${row.date ?? ""}"></td>
      <td><input name="vendor" value="${escapeHtml(row.vendor ?? "")}" maxlength="80"></td>
      <td>${categorySelect(row.category)}</td>
      <td class="num"><input name="total" inputmode="decimal" value="${row.total ?? ""}"></td>
      <td class="actions">
        <button class="icon" data-action="save" title="Save">✔</button>
        <button class="icon" data-action="cancel" title="Cancel">✖</button>
      </td>`;
  } else {
    tr.innerHTML = `
      <td>${row.date || "—"}</td>
      <td>${escapeHtml(row.vendor) || "<em>unknown vendor</em>"}</td>
      <td><span class="chip">${escapeHtml(row.category)}</span></td>
      <td class="num">${money(row.total)}</td>
      <td class="actions">
        <button class="icon" data-action="edit" title="Edit row">✎</button>
        <button class="icon delete" data-action="delete" title="Delete row">🗑</button>
      </td>`;
  }
  return tr;
}

// ---------- dashboard ----------

function renderSummary(s) {
  const hasData = s.receipts > 0;
  $("#stats").hidden = !hasData;
  $("#charts").hidden = !hasData || (s.months.length === 0 && s.categories.length === 0);
  if (!hasData) return;

  const thisMonth = new Date().toISOString().slice(0, 7);
  const monthRow = s.months.find((m) => m.month === thisMonth);
  $("#stat-month").textContent = money(monthRow ? monthRow.total : 0);
  $("#stat-count").textContent = s.receipts;
  $("#stat-top").textContent = s.top_vendor
    ? `${s.top_vendor.vendor} (${money(s.top_vendor.total)})`
    : "—";

  barChart($("#chart-months"), s.months.map((m) => ({
    label: monthLabel(m.month), value: m.total, detail: `${m.n} receipt${m.n === 1 ? "" : "s"}`,
  })), "var(--accent)");
  barChart($("#chart-categories"), s.categories.map((c) => ({
    label: c.category, value: c.total, detail: `${c.n} receipt${c.n === 1 ? "" : "s"}`,
  })), "var(--accent-2)");
}

function monthLabel(iso) {
  const [y, m] = iso.split("-");
  return new Date(y, m - 1, 1).toLocaleString("en-US", { month: "short" });
}

/* Minimal single-series vertical bar chart, direct-labeled, with hover
 * tooltips. One hue per chart (magnitude, not identity — labels carry
 * identity), thin marks, hairline baseline. */
function barChart(container, data, color) {
  container.innerHTML = "";
  if (!data.length) return;

  const W = 340, H = 180, pad = { top: 22, right: 6, bottom: 22, left: 6 };
  const max = Math.max(...data.map((d) => d.value), 0.01);
  const innerW = W - pad.left - pad.right;
  const innerH = H - pad.top - pad.bottom;
  const slot = innerW / data.length;
  const barW = Math.min(44, slot - 8);

  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);

  let marks = `<line class="baseline" x1="${pad.left}" y1="${H - pad.bottom}" x2="${W - pad.right}" y2="${H - pad.bottom}"/>`;
  data.forEach((d, i) => {
    const h = Math.max(2, (d.value / max) * innerH);
    const x = pad.left + slot * i + (slot - barW) / 2;
    const y = H - pad.bottom - h;
    marks += `
      <g class="bar" data-i="${i}">
        <rect x="${x}" y="${y}" width="${barW}" height="${h}" rx="3" fill="${color}"/>
        <rect x="${pad.left + slot * i}" y="${pad.top - 10}" width="${slot}" height="${innerH + 10}" fill="transparent"/>
        <text class="value" x="${x + barW / 2}" y="${y - 5}" text-anchor="middle">$${Math.round(d.value)}</text>
        <text x="${x + barW / 2}" y="${H - 7}" text-anchor="middle">${escapeHtml(d.label)}</text>
      </g>`;
  });
  svg.innerHTML = marks;

  svg.addEventListener("mousemove", (event) => {
    const group = event.target.closest("g.bar");
    if (!group) { tooltip.hidden = true; return; }
    const d = data[Number(group.dataset.i)];
    tooltip.textContent = `${d.label}: ${money(d.value)} · ${d.detail}`;
    tooltip.style.left = `${event.clientX + 12}px`;
    tooltip.style.top = `${event.clientY - 30}px`;
    tooltip.hidden = false;
  });
  svg.addEventListener("mouseleave", () => { tooltip.hidden = true; });

  container.appendChild(svg);
}

// ---------- data flow ----------

async function refresh() {
  const [rows, summary] = await Promise.all([
    api(`/api/receipts?${filters()}`),
    api("/api/summary"),
  ]);
  render(rows);
  renderSummary(summary);
}

async function upload(file) {
  $("#drop-idle").hidden = true;
  $("#drop-busy").hidden = false;
  message.hidden = true;
  try {
    const form = new FormData();
    form.append("file", file);
    const row = await api("/api/receipts", { method: "POST", body: form });

    const missing = [];
    if (!row.vendor) missing.push("vendor");
    if (!row.date) missing.push("date");
    if (row.total == null) missing.push("total");
    showMessage(
      missing.length
        ? `Added — but the ${missing.join(" and ")} didn't come through. Click ✎ to fill ${missing.length === 1 ? "it" : "them"} in.`
        : `Added: ${row.vendor} — ${money(row.total)} on ${row.date} (${row.category}).`,
      "ok",
    );
    await refresh();
    rowsBody.querySelector(`tr[data-id="${row.id}"]`)?.classList.add("flash");
  } catch (err) {
    showMessage(err.message, "err");
  } finally {
    $("#drop-idle").hidden = false;
    $("#drop-busy").hidden = true;
    fileInput.value = "";
  }
}

// ---------- events ----------

fileInput.addEventListener("change", () => {
  if (fileInput.files[0]) upload(fileInput.files[0]);
});

["dragover", "dragleave", "drop"].forEach((name) =>
  dropzone.addEventListener(name, (event) => {
    event.preventDefault();
    dropzone.classList.toggle("dragover", name === "dragover");
    if (name === "drop" && event.dataTransfer.files[0]) upload(event.dataTransfer.files[0]);
  }),
);

rowsBody.addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-action]");
  const tr = event.target.closest("tr[data-id]");
  if (!tr) return;
  const id = Number(tr.dataset.id);

  if (!button) {
    // row click (not a button, not while editing): toggle raw OCR text
    if (editingId !== id && !event.target.closest("input, select")) {
      expandedId = expandedId === id ? null : id;
      await refresh();
    }
    return;
  }

  try {
    switch (button.dataset.action) {
      case "edit":
        editingId = id;
        expandedId = null;
        await refresh();
        break;
      case "cancel":
        editingId = null;
        await refresh();
        break;
      case "save": {
        const totalRaw = tr.querySelector('[name="total"]').value.trim();
        await api(`/api/receipts/${id}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            vendor: tr.querySelector('[name="vendor"]').value,
            date: tr.querySelector('[name="date"]').value,
            category: tr.querySelector('[name="category"]').value,
            total: totalRaw === "" ? null : totalRaw,
          }),
        });
        editingId = null;
        await refresh();
        break;
      }
      case "delete":
        await api(`/api/receipts/${id}`, { method: "DELETE" });
        await refresh();
        break;
    }
  } catch (err) {
    showMessage(err.message, "err");
  }
});

let debounce;
["#filter-vendor", "#filter-from", "#filter-to"].forEach((sel) =>
  $(sel).addEventListener("input", () => {
    clearTimeout(debounce);
    debounce = setTimeout(refresh, 250);
  }),
);

$("#export-btn").addEventListener("click", () => {
  window.location.href = `/api/export.csv?${filters()}`;
});

// ---------- boot ----------

(async () => {
  try {
    CATEGORIES = await api("/api/categories");
    await refresh();
  } catch (err) {
    showMessage(err.message, "err");
  }
})();
