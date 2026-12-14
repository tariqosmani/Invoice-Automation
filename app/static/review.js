// Everything from an invoice is written with textContent or .value, never as HTML.
const $ = (id) => document.getElementById(id);
const FIELDS = [
  "vendor_name", "invoice_number", "invoice_type", "issue_date", "due_date", "currency",
  "subtotal", "tax_total", "grand_total", "po_number", "payment_terms", "vendor_tax_id",
  "vendor_bank_iban", "vendor_bank_account", "vendor_bank_swift", "vendor_email", "customer_name",
];
const LOW = 0.8;
const REASONS = {
  same_file: "Same file as another invoice",
  same_number: "Same vendor and invoice number",
  similar_invoice: "Similar invoice already exists",
  bank_changed: "Bank details differ",
  unusual_amount: "Unusual amount",
  totals: "Totals do not add up",
  po_mismatch: "Does not match the purchase order",
  processing_failed: "Processing failed",
  checks_or_low_confidence: "Failed checks or low confidence",
};
let page = 1;
let current = null;
let original = {};

function element(tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = text ?? "";
  if (className) node.className = className;
  return node;
}

function show(view) {
  for (const id of ["login", "list", "stats", "detail"]) $(id).hidden = id !== view;
  $("back").hidden = view !== "detail" && view !== "stats";
  $("showstats").hidden = view !== "list";
  $("signout").hidden = view === "login";
}

async function api(path, options = {}, base = "/api/v1/invoices") {
  const response = await fetch(base + path, {
    ...options,
    headers: { "X-API-Key": sessionStorage.getItem("apiKey"), "Content-Type": "application/json" },
  });
  if (response.status === 401) {
    sessionStorage.removeItem("apiKey");
    show("login");
    throw new Error("That API key was not accepted.");
  }
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = body.detail;
    throw new Error(Array.isArray(detail) ? detail.map((d) => d.msg).join("; ") : detail || response.statusText);
  }
  return body;
}

// Every user action goes through here so that failures are shown, not swallowed.
async function run(action) {
  $("message").textContent = "";
  try {
    await action();
  } catch (error) {
    $("message").textContent = error.message;
  }
}

async function loadList() {
  const query = new URLSearchParams({ page, page_size: 20 });
  for (const [name, value] of new FormData($("filters"))) if (value) query.set(name, value);
  const data = await api("?" + query);
  $("rows").replaceChildren(...data.items.map((item) => {
    const row = document.createElement("tr");
    const open = element("button", item.vendor_name || item.original_filename);
    const first = document.createElement("td");
    first.append(open);
    row.append(first,
      element("td", item.invoice_number),
      element("td", item.grand_total === null ? "" : `${item.grand_total} ${item.currency || ""}`),
      element("td", item.status.replace("_", " ")),
      element("td", item.created_at.slice(0, 10)));
    row.addEventListener("click", () => run(() => openInvoice(item.id)));
    return row;
  }));
  if (!data.items.length) $("message").textContent = "No invoices match.";
  $("pageinfo").textContent = `Page ${data.page} of ${data.total_pages} (${data.total} invoices)`;
  $("previous").disabled = data.page <= 1;
  $("next").disabled = data.page >= data.total_pages;
  show("list");
}

const percent = (value) => (value === null ? "-" : `${Math.round(value * 100)}%`);
const dollars = (value) => (value === null ? "cost unknown" : `$${value.toFixed(4)}`);
const count = (value) => Math.round(value).toLocaleString("en-US");

function duration(hours) {
  if (hours === null) return "-";
  if (hours < 1) return `${Math.round(hours * 60)} min`;
  return hours < 48 ? `${hours.toFixed(1)} h` : `${(hours / 24).toFixed(1)} days`;
}

async function loadStats() {
  const { operations: ops } = await api("/stats");
  $("basis").textContent = `${ops.finished} finished invoice(s), all time.`;
  $("tiles").replaceChildren(...[
    ["Touchless rate", percent(ops.touchless_rate), "No person touched it"],
    ["Exception rate", percent(ops.exception_rate), "Had a problem"],
    ["On hold now", ops.held, "Need review or failed"],
    ["Receipt to approval", duration(ops.avg_hours_to_approval), `Average of ${ops.approval_count} approved`],
    ["AI tokens per invoice", ops.avg_tokens === null ? "unknown" : count(ops.avg_tokens),
      `Known for ${ops.usage_known}, unknown for ${ops.usage_unknown}`],
    ["AI cost per invoice", dollars(ops.avg_cost_usd), "Estimate from the set prices"],
  ].map(([name, value, note]) => {
    const tile = document.createElement("div");
    const number = element("dd", value);
    number.append(element("small", note));
    tile.append(element("dt", name), number);
    return tile;
  }));
  $("holds").replaceChildren(...ops.hold_reasons.map((hold) => {
    const row = document.createElement("tr");
    row.append(element("td", REASONS[hold.reason] || hold.reason), element("td", hold.count));
    return row;
  }));
  if (!ops.hold_reasons.length) {
    const row = document.createElement("tr");
    row.append(element("td", "Nothing is on hold."), element("td", 0));
    $("holds").append(row);
  }
  show("stats");
}

async function openInvoice(id) {
  const [invoice, log] = await Promise.all([api("/" + id), api(`/${id}/log`)]);
  current = id;
  const data = invoice.extracted_data || {};
  $("title").textContent = data.vendor_name || invoice.original_filename;
  $("state").textContent =
    `Status: ${invoice.status.replace("_", " ")}. Approval: ${invoice.approval_status.replaceAll("_", " ")}. ` +
    `Confidence: ${invoice.confidence_score === null ? "-" : Math.round(invoice.confidence_score * 100) + "%"}`;

  const used = invoice.ai_usage;
  $("usage").textContent = used
    ? `AI tokens: ${count(used.input_tokens + used.output_tokens)} (${count(used.input_tokens)} in, ` +
      `${count(used.output_tokens)} out). Estimate: ${dollars(used.estimated_cost_usd)}`
    : "AI tokens: unknown";

  const reasons = log.filter((entry) =>
    ["failed", "needs_review"].includes(entry.status) ||
    ["validation", "po_matching"].includes(entry.step))
    .filter((entry) => entry.step !== "risk").map((entry) => `${entry.step}: ${entry.message}`);
  if (invoice.error_message) reasons.push(invoice.error_message);
  $("reasons").replaceChildren(
    ...(invoice.status === "done" ? [] : reasons).map((reason) => element("li", reason)));

  original = {};
  $("fields").replaceChildren(...FIELDS.map((name) => {
    const confidence = invoice.confidence[name];
    const low = confidence !== undefined && confidence < LOW;
    const label = element("label", "", low ? "low" : "");
    const note = low ? ` (check: ${Math.round(confidence * 100)}% sure)` : "";
    const input = document.createElement("input");
    input.name = name;
    if (name.endsWith("_date")) input.type = "date";
    input.value = original[name] = data[name] ?? "";
    label.append(element("span", name.replaceAll("_", " ") + note), input);
    return label;
  }));

  $("lines").replaceChildren(...invoice.line_items.map((line) => {
    const row = document.createElement("tr");
    for (const key of ["description", "quantity", "unit_price", "net_amount"]) row.append(element("td", line[key]));
    return row;
  }));
  $("log").replaceChildren(...log.map((entry) =>
    element("li", `${entry.created_at.slice(0, 19).replace("T", " ")} ${entry.step}: ${entry.status}. ${entry.message || ""}`)));

  const held = invoice.risk_flags.some((flag) => !flag.cleared_at);
  $("risk").hidden = !invoice.risk_flags.length;
  $("flags").replaceChildren(...invoice.risk_flags.map((flag) => {
    const item = element("li", flag.reason);
    if (flag.cleared_at) {
      item.append(element("em", ` Cleared by ${flag.cleared_by} on ${flag.cleared_at.slice(0, 10)}.`));
    } else {
      const clear = element("button", "Clear");
      clear.type = "button";
      clear.addEventListener("click", () => run(() => clearFlag(flag.id)));
      item.append(clear);
    }
    return item;
  }));

  const bank = {
    iban: data.vendor_bank_iban, account: data.vendor_bank_account, swift: data.vendor_bank_swift,
  };
  $("bank").hidden = !invoice.vendor_id || !Object.values(bank).some(Boolean);
  $("bank").onclick = () => run(() => saveBank(invoice.vendor_id, bank, invoice.vendor_record_bank));

  const decided = ["approved", "rejected"].includes(invoice.approval_status);
  $("approve").disabled = decided || held || invoice.status !== "done";
  $("reject").disabled = decided;
  $("pages").replaceChildren(element("p", "Loading document..."));
  show("detail");

  try {
    const { pages } = await api(`/${id}/pages`);
    if (current !== id) return;
    $("pages").replaceChildren(...pages.map((source, index) => {
      const image = document.createElement("img");
      image.src = source;
      image.alt = `Page ${index + 1}`;
      return image;
    }));
  } catch (error) {
    $("pages").replaceChildren(element("p", "Document not available: " + error.message));
  }
}

// Clearing and bank changes are recorded under a person's name.
function personName() {
  const name = $("person").value.trim() || (prompt("Your name (it is recorded):") || "").trim();
  if (!name) throw new Error("Enter your name first.");
  sessionStorage.setItem("person", name);
  $("person").value = name;
  return name;
}

async function clearFlag(flagId) {
  const name = personName();
  const note = prompt("Why is this safe? (optional note)");
  if (note === null) return;
  await api(`/${current}/flags/${flagId}/clear`, {
    method: "POST",
    body: JSON.stringify({ cleared_by: name, note: note.trim() || null }),
  });
  await openInvoice(current);
  $("message").textContent = "Flag cleared. Press Save and mark reviewed when every flag is cleared.";
}

async function saveBank(vendorId, bank, record) {
  const name = personName();
  const show = (details) =>
    Object.entries(details || {}).filter(([, value]) => value).map(([key, value]) => `${key}: ${value}`).join(", ") || "none";
  if (!confirm(`Change the vendor's trusted bank details?\n\nNow: ${show(record)}\nNew: ${show(bank)}\n\nOnly do this after confirming with the vendor.`)) return;
  await api(`/${vendorId}/bank-details`,
    { method: "PUT", body: JSON.stringify({ ...bank, changed_by: name }) }, "/api/v1/vendors");
  await openInvoice(current);
  $("message").textContent = "Vendor bank details saved.";
}

$("person").value = sessionStorage.getItem("person") || "";
$("login").addEventListener("submit", (event) => {
  event.preventDefault();
  sessionStorage.setItem("apiKey", $("key").value.trim());
  $("key").value = "";
  run(loadList);
});
$("signout").addEventListener("click", () => {
  sessionStorage.removeItem("apiKey");
  show("login");
});
$("showstats").addEventListener("click", () => run(loadStats));
$("back").addEventListener("click", () => run(loadList));
$("filters").addEventListener("submit", (event) => {
  event.preventDefault();
  page = 1;
  run(loadList);
});
$("previous").addEventListener("click", () => { page -= 1; run(loadList); });
$("next").addEventListener("click", () => { page += 1; run(loadList); });

$("edit").addEventListener("submit", (event) => {
  event.preventDefault();
  const corrections = [...new FormData(event.target)]
    .filter(([name, value]) => value !== String(original[name]))
    .map(([name, value]) => ({ field_name: name, corrected_value: value === "" ? null : value }));
  run(async () => {
    await api(`/${current}/review`, { method: "PATCH", body: JSON.stringify({ corrections }) });
    await openInvoice(current);
    const held = !$("risk").hidden && $("flags").querySelector("button");
    $("message").textContent = `Saved. ${corrections.length} field(s) corrected.` +
      (held ? " The invoice stays on hold until the risk flags are cleared." : "");
  });
});

for (const action of ["approve", "reject"]) {
  $(action).addEventListener("click", () => {
    if (!confirm(`${action === "approve" ? "Approve" : "Reject"} this invoice? This cannot be undone here.`)) return;
    run(async () => {
      await api(`/${current}/${action}`, { method: "POST" });
      await openInvoice(current);
    });
  });
}

if (sessionStorage.getItem("apiKey")) run(loadList);
else show("login");
