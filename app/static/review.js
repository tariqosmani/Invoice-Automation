// Everything from an invoice is written with textContent or .value, never as HTML.
const $ = (id) => document.getElementById(id);
const FIELDS = [
  "vendor_name", "invoice_number", "invoice_type", "issue_date", "due_date", "currency",
  "subtotal", "tax_total", "grand_total", "po_number", "payment_terms", "vendor_tax_id",
  "vendor_bank_iban", "vendor_bank_account", "vendor_bank_swift", "vendor_email", "customer_name",
];
const LOW = 0.8;
// What happened, and what the person can do about it.
const REASONS = {
  same_file: ["Same file uploaded twice", "Compare the two, then reject the copy or clear the flag."],
  same_number: ["Invoice number already used", "Check you are not paying this vendor twice."],
  similar_invoice: ["Looks like an earlier invoice", "Check you are not paying this vendor twice."],
  bank_changed: ["Bank details changed", "Confirm with the vendor before paying."],
  unusual_amount: ["Amount is unusually high", "Check the total against the document."],
  totals: ["Totals do not add up", "Correct the amounts, then save."],
  po_mismatch: ["Does not match the purchase order", "Compare the invoice with the order."],
  processing_failed: ["Could not be read", "Open the invoice and look at its processing log."],
  checks_or_low_confidence: ["Please check the details", "Correct any wrong fields, then save."],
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

const dollars = (value) => (value === null ? "cost unknown" : `$${value.toFixed(4)}`);
const count = (value) => Math.round(value).toLocaleString("en-US");
const plural = (n) => `${n} invoice${n === 1 ? "" : "s"}`;

function duration(hours) {
  if (hours < 1) return `${Math.round(hours * 60)} min`;
  return hours < 48 ? `${hours.toFixed(1)} hours` : `${(hours / 24).toFixed(1)} days`;
}

// Open the invoice list showing one status.
function showInvoices(status) {
  $("filters").reset();
  $("filters").elements.status.value = status;
  page = 1;
  run(loadList);
}

function linkButton(text, status) {
  const button = element("button", text);
  button.type = "button";
  button.addEventListener("click", () => showInvoices(status));
  return button;
}

async function loadStats() {
  const { operations: ops, invoices_by_status: by } = await api("/stats");

  $("banner").textContent = ops.held
    ? `${plural(ops.held)} ${ops.held === 1 ? "needs" : "need"} your attention.`
    : "Nothing needs your attention.";
  $("banner").classList.toggle("alert", ops.held > 0);

  const groups = [
    ["done", "Done", by.done || 0, "done"],
    ["needs_review", "Needs review", by.needs_review || 0, "needs_review"],
    ["failed", "Failed", by.failed || 0, "failed"],
    ["waiting", "Waiting", by.pending || 0, "pending"],
    ["waiting", "Processing", by.processing || 0, "processing"],
  ].filter(([, , n]) => n);
  $("stack").replaceChildren(...groups.map(([color, , n]) => {
    const part = element("span", "", color);
    part.style.flex = n;
    return part;
  }));
  $("legend").replaceChildren(...groups.map(([color, name, n, status]) => {
    const button = linkButton("", status);
    button.append(element("span", "", "dot " + color), `${name}: ${n}`);
    return button;
  }));
  if (!groups.length) $("legend").textContent = "No invoices yet.";

  $("holdbox").hidden = !ops.hold_reasons.length;
  $("holds").replaceChildren(...ops.hold_reasons.map((hold) => {
    const [title, help] = REASONS[hold.reason] || [hold.reason, ""];
    const text = element("div");
    text.append(element("b", `${title} (${hold.count})`), element("p", help));
    const meter = element("span", "", "meter");
    meter.style.width = `${(hold.count / ops.held) * 100}%`;
    const item = document.createElement("li");
    item.append(text, linkButton("Show", hold.reason === "processing_failed" ? "failed" : "needs_review"), meter);
    return item;
  }));

  const outOf = (rate) => (rate === null ? "-" : `${Math.round(rate * ops.finished)} of ${ops.finished}`);
  const share = (rate, text) => (rate === null ? "No finished invoices yet" : `${Math.round(rate * 100)}% ${text}`);
  const tokens = ops.avg_tokens;
  $("tiles").replaceChildren(...[
    ["Done without a person", outOf(ops.touchless_rate), share(ops.touchless_rate, "of finished invoices")],
    ["Had a problem", outOf(ops.exception_rate), share(ops.exception_rate, "of finished invoices")],
    ["Time to approve", ops.avg_hours_to_approval === null ? "-" : duration(ops.avg_hours_to_approval),
      ops.approval_count ? `Average of ${plural(ops.approval_count)}` : "Nothing approved yet"],
    ["AI use per invoice", tokens === null ? "None yet" : `${count(tokens)} tokens`,
      tokens === null ? "Appears after you process a new invoice"
        : `Recorded for ${ops.usage_known} of ${ops.finished}`],
    ["AI cost per invoice", ops.avg_cost_usd !== null ? dollars(ops.avg_cost_usd) : "-",
      ops.avg_cost_usd !== null ? "Estimate"
        : tokens === null ? "Needs recorded AI use first" : "Set the AI prices in .env to see this"],
  ].map(([name, value, note]) => {
    const tile = document.createElement("div");
    const number = element("dd", value);
    number.append(element("small", note));
    tile.append(element("dt", name), number);
    return tile;
  }));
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

  const onHold = held || invoice.status === "needs_review";
  const report = invoice.agent_report;
  $("agent").hidden = !onHold && !report;
  $("investigate").hidden = !onHold;
  $("investigate").disabled = false;
  $("investigate").textContent = report ? "Investigate again" : "Investigate";
  showReport(report);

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

// The model wrote this after reading the invoice, so it is shown as plain text too.
function showReport(report) {
  if (!report) return $("finding").replaceChildren();
  const evidence = document.createElement("ul");
  evidence.append(...report.evidence.map((fact) => element("li", fact)));
  $("finding").replaceChildren(
    element("b", "Why it is held"), element("p", report.why_held),
    element("b", "Evidence"), evidence,
    element("b", "Proposed fix"), element("p", report.proposed_fix),
    element("p", `Confidence: ${Math.round(report.confidence * 100)}%. ` +
      `Investigated ${report.created_at.slice(0, 16).replace("T", " ")} UTC.`, "hint"));
}

async function investigate() {
  const id = current;
  $("investigate").disabled = true;
  $("investigate").textContent = "Investigating...";
  try {
    await api(`/${id}/investigate`, { method: "POST" });
  } finally {
    // Also after a failure, so the log shows what happened.
    if (current === id) await openInvoice(id);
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
$("investigate").addEventListener("click", () => run(investigate));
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
