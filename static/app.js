/* Receipt → Spreadsheet frontend.
 * Plain JS, no framework: fetch the rows, render the table, wire the events.
 * State lives on the server (per-session); this file only mirrors it.
 */
"use strict";

const $ = (sel) => document.querySelector(sel);

const dropzone = $("#dropzone");
const fileInput = $("#file-input");
const message = $("#message");
const tableSection = $("#table-section");
const emptyState = $("#empty-state");
const rowsBody = $("#rows");

let editingId = null;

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

function money(value) {
  return value == null ? "—" : `$${value.toFixed(2)}`;
}

async function api(path, options) {
  const res = await fetch(path, options);
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `Request failed (${res.status})`);
  }
  return res.json();
}

// ---------- rendering ----------

function render(rows) {
  rowsBody.innerHTML = "";
  for (const row of rows) rowsBody.appendChild(renderRow(row));

  const total = rows.reduce((sum, r) => sum + (r.total ?? 0), 0);
  $("#row-count").textContent = `${rows.length} receipt${rows.length === 1 ? "" : "s"}`;
  $("#sum").textContent = money(total);

  const anyFilter = filters().size > 0;
  tableSection.hidden = rows.length === 0 && !anyFilter;
  emptyState.hidden = rows.length > 0 || anyFilter;
}

function renderRow(row) {
  const tr = document.createElement("tr");
  tr.dataset.id = row.id;

  if (editingId === row.id) {
    tr.innerHTML = `
      <td><input type="date" name="date" value="${row.date ?? ""}"></td>
      <td><input name="vendor" value="${escapeHtml(row.vendor ?? "")}" maxlength="80"></td>
      <td class="num"><input name="total" inputmode="decimal" value="${row.total ?? ""}"></td>
      <td class="actions">
        <button class="icon" data-action="save" title="Save">✔</button>
        <button class="icon" data-action="cancel" title="Cancel">✖</button>
      </td>`;
  } else {
    tr.innerHTML = `
      <td>${row.date || "—"}</td>
      <td>${escapeHtml(row.vendor) || "<em>unknown vendor</em>"}</td>
      <td class="num">${money(row.total)}</td>
      <td class="actions">
        <button class="icon" data-action="edit" title="Edit">✎</button>
        <button class="icon delete" data-action="delete" title="Delete">🗑</button>
      </td>`;
  }
  return tr;
}

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text ?? "";
  return div.innerHTML;
}

async function refresh() {
  render(await api(`/api/receipts?${filters()}`));
}

// ---------- upload ----------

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
        ? `Added — but I couldn't read the ${missing.join(" or ")}. Click ✎ to fill it in.`
        : `Added: ${row.vendor} — ${money(row.total)} on ${row.date}.`,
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
  if (!button) return;
  const tr = button.closest("tr");
  const id = Number(tr.dataset.id);

  try {
    switch (button.dataset.action) {
      case "edit":
        editingId = id;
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

refresh().catch((err) => showMessage(err.message, "err"));
