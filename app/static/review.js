// Everything from an invoice is written with textContent or .value, never as HTML.
const $ = (id) => document.getElementById(id);
const demo = document.body.hasAttribute("data-demo");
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
  receipt_awaiting_receipt: ["Waiting for goods receipts", "Record the delivery against the purchase order, then save the invoice review."],
  receipt_mismatch: ["Three-way match has discrepancies", "Open the invoice to compare the order, receipts and billed quantities."],
  processing_failed: ["Could not be read", "Open the invoice and look at its processing log."],
  checks_or_low_confidence: ["Please check the details", "Correct any wrong fields, then save."],
};
const RECEIPT_STATUS = {
  matched: "Matched", awaiting_receipt: "Waiting for goods receipts", mismatch: "Discrepancies found",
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
  $("signout").hidden = demo || view === "login";
}

async function api(path, options = {}, base = "/api/v1/invoices") {
  const headers = { "Content-Type": "application/json" };
  if (!demo) headers["X-API-Key"] = sessionStorage.getItem("apiKey");
  const response = await fetch(base + path, {
    ...options,
    headers,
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
  $("receipt-counts").replaceChildren(...Object.entries(RECEIPT_STATUS).map(([status, label]) => {
    const tile = document.createElement("div");
    tile.append(element("dt", label), element("dd", count(ops.receipt_match_counts[status] || 0)));
    return tile;
  }));

  const outOf = (rate) => (rate === null ? "-" : `${Math.round(rate * ops.finished)} of ${ops.finished}`);
  const share = (rate, text) => (rate === null ? "No finished invoices yet" : `${Math.round(rate * 100)}% ${text}`);
  const tokens = ops.avg_tokens;
  $("tiles").replaceChildren(...[
    ["Done without a person", outOf(ops.touchless_rate), share(ops.touchless_rate, "of finished invoices")],
    ["Had a problem", outOf(ops.exception_rate), share(ops.exception_rate, "of finished invoices")],
    ["Time to approve", ops.avg_hours_to_approval === null ? "-" : duration(ops.avg_hours_to_approval),
      ops.approval_count ? `Average of ${plural(ops.approval_count)}` : "Nothing approved yet"],
    ["AI use per invoice", tokens === null ? (demo ? "No model calls" : "None yet") : `${count(tokens)} tokens`,
      tokens === null ? (demo ? "Uses structured invoice data" : "Appears after you process a new invoice")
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
    : demo ? "Source: embedded invoice XML · processed without a model" : "AI tokens: unknown";

  const reasons = log.filter((entry) =>
    ["failed", "needs_review"].includes(entry.status) ||
    ["validation", "po_matching"].includes(entry.step))
    .filter((entry) => entry.step !== "risk").map((entry) => `${entry.step}: ${entry.message}`);
  if (invoice.error_message) reasons.push(invoice.error_message);
  $("reasons").replaceChildren(
    ...(invoice.status === "done" ? [] : reasons).map((reason) => element("li", reason)));

  const receipt = invoice.receipt_match;
  $("receipt-match").hidden = !receipt;
  if (receipt) {
    $("receipt-status").textContent = `${RECEIPT_STATUS[receipt.status]} · PO ${receipt.po_number}`;
    $("receipt-numbers").textContent = receipt.receipts.length
      ? `Receipts: ${receipt.receipts.join(", ")}` : "No receipts recorded.";
    $("receipt-issues").replaceChildren(...receipt.issues.map((issue) => element("li", issue.reason)));
    $("receipt-lines").replaceChildren(...receipt.lines.map((line) => {
      const row = document.createElement("tr");
      const label = `${line.po_line_number} ${line.description}`.trim();
      for (const value of [label, line.ordered_quantity, line.received_quantity,
        line.previously_billed, line.invoice_quantity]) {
        row.append(element("td", value ?? "—"));
      }
      return row;
    }));
  }

  original = {};
  const fields = demo ? FIELDS.filter((name) => data[name] != null &&
    !["vendor_email", "vendor_tax_id"].includes(name) && !name.startsWith("vendor_bank_")) : FIELDS;
  $("fields").replaceChildren(...fields.map((name) => {
    const confidence = invoice.confidence[name];
    const low = confidence !== undefined && confidence < LOW;
    const label = element("label", "", low ? "low" : "");
    const note = low ? ` (check: ${Math.round(confidence * 100)}% sure)` : "";
    const input = document.createElement("input");
    input.name = name;
    input.readOnly = demo;
    if (name.endsWith("_date")) input.type = "date";
    input.value = original[name] = data[name] ?? "";
    label.append(element("span", name.replaceAll("_", " ") + note), input);
    return label;
  }));

  $("lines").replaceChildren(...invoice.line_items.map((line) => {
    const row = document.createElement("tr");
    for (const key of ["description", "quantity", "unit_price", "net_amount"]) row.append(element("td", line[key]));
    const coding = element("td", "");
    if (demo) {
      coding.textContent = line.account_code || "—";
      row.append(coding);
      return row;
    }
    const suggestion = line.account_suggestion;
    const form = document.createElement("form");
    const code = document.createElement("input");
    code.setAttribute("aria-label", `Ledger account for line ${line.line_number}`);
    code.value = line.account_code ?? suggestion?.account_code ?? "";
    code.maxLength = 50;
    code.required = true;
    const save = element("button", "Confirm account");
    const status = element("p", line.account_code ? `Confirmed account ${line.account_code}` : "", "hint");
    coding.append(element("p", suggestion
      ? `Suggested ${suggestion.account_code} · ${Math.round(suggestion.confidence * 100)}% confidence (${suggestion.matching_lines} matching lines)`
      : "No suggestion", "hint"), status, form);
    form.append(code, save);
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      run(async () => {
        save.disabled = true;
        try {
          const saved = await api(`/${id}/lines/${line.id}/account`, {
            method: "PUT",
            body: JSON.stringify({ account_code: code.value.trim() }),
          });
          code.value = saved.account_code;
          status.textContent = `Confirmed account ${saved.account_code}`;
        } finally {
          save.disabled = false;
        }
      });
    });
    row.append(coding);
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
    } else if (!demo) {
      const clear = element("button", "Clear");
      clear.type = "button";
      clear.addEventListener("click", () => run(() => clearFlag(flag.id)));
      item.append(clear);
    }
    return item;
  }));

  const onHold = held || invoice.status === "needs_review";
  const report = invoice.agent_report;
  const canDecideFix = onHold && invoice.approval_status === "pending_approval";
  $("agent").hidden = demo || (!onHold && !report);
  $("investigate").hidden = !onHold;
  $("investigate").disabled = false;
  $("investigate").textContent = report ? "Investigate again" : "Investigate";
  showReport(report, canDecideFix);

  const bank = {
    iban: data.vendor_bank_iban, account: data.vendor_bank_account, swift: data.vendor_bank_swift,
  };
  $("bank").hidden = demo || !invoice.vendor_id || !Object.values(bank).some(Boolean);
  $("bank").onclick = () => run(() => saveBank(invoice.vendor_id, bank, invoice.vendor_record_bank));

  const decided = ["approved", "rejected"].includes(invoice.approval_status);
  $("approve").disabled = decided || held || invoice.status !== "done";
  $("reject").disabled = decided;
  $("pages").replaceChildren(element("p", "Loading document..."));
  show("detail");

  try {
    const { pages, xml } = await api(`/${id}/pages`);
    if (current !== id) return;
    if (typeof xml === "string") {
      $("pages").replaceChildren(element("pre", xml, "source-xml"));
      return;
    }
    $("pages").replaceChildren(...pages.map((source, index) => {
      const image = document.createElement("img");
      image.src = source;
      image.alt = `Page ${index + 1}`;
      return image;
    }));
  } catch (error) {
    if (current !== id) return;
    $("pages").replaceChildren(element("p", "Document not available: " + error.message));
  }
}

// The model wrote this after reading the invoice, so it is shown as plain text too.
function showReport(report, canDecideFix) {
  if (!report) return $("finding").replaceChildren();
  const evidence = document.createElement("ul");
  evidence.append(...report.evidence.map((fact) => element("li", fact)));
  $("finding").replaceChildren(
    element("b", "Why it is held"), element("p", report.why_held),
    element("b", "Evidence"), evidence,
    element("b", "Proposed fix"), element("p", report.proposed_fix),
    element("p", `Confidence: ${Math.round(report.confidence * 100)}%. ` +
      `Investigated ${report.created_at.slice(0, 16).replace("T", " ")} UTC.`, "hint"));
  if (report.supplier_email_draft) showSupplierDraft(report.supplier_email_draft);
  if (!report.changes?.length) return;

  const changes = document.createElement("ul");
  for (const change of report.changes) {
    const field = change.field_name.replaceAll("_", " ");
    changes.append(element("li", `${field}: ${change.previous_value ?? "(blank)"} → ${change.corrected_value}`));
  }
  $("finding").append(element("b", "Proposed field changes"), changes);
  if (report.decision) {
    $("finding").append(element("p", report.decision === "approve" ? "Fix applied." : "Fix rejected."));
    return;
  }
  if (!canDecideFix) return;

  const actions = element("div", "", "actions");
  const id = current;
  for (const [decision, label] of [["approve", "Apply proposed fix"], ["reject", "Reject proposed fix"]]) {
    const button = element("button", label);
    button.type = "button";
    button.addEventListener("click", () => run(async () => {
      if (decision === "approve" && !confirm("Apply the listed changes to this invoice?")) return;
      const name = personName();
      for (const control of actions.children) control.disabled = true;
      try {
        await api(`/${id}/agent-reports/${report.id}/decision`, {
          method: "POST",
          body: JSON.stringify({ decision, decided_by: name }),
        });
        if (current !== id) return;
        await openInvoice(id);
        $("message").textContent = decision === "approve"
          ? "Fix applied. Review the invoice and clear any open risk flags before approving it."
          : "Fix rejected.";
      } finally {
        for (const control of actions.children) control.disabled = false;
      }
    }));
    actions.append(button);
  }
  $("finding").append(actions);
}

function showSupplierDraft(draft) {
  const form = document.createElement("form");
  const subject = document.createElement("input");
  subject.value = draft.subject;
  subject.required = true;
  subject.maxLength = 150;
  const body = document.createElement("textarea");
  body.value = draft.body;
  body.required = true;
  body.rows = 7;
  body.maxLength = 3000;
  const subjectLabel = element("label", "Subject ");
  const bodyLabel = element("label", "Message ");
  subjectLabel.append(subject);
  bodyLabel.append(body);
  const open = element("button", "Open in email app");
  open.type = "submit";
  form.append(
    element("h4", "Supplier email draft"),
    element("p", "Review the draft, then add the supplier’s verified address and send it from your email app.", "hint"),
    subjectLabel, bodyLabel, open,
  );
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    run(() => {
      const title = subject.value.trim();
      const message = body.value.trim().replace(/\r?\n/g, "\r\n");
      if (!title || !message) throw new Error("Enter an email subject and message.");
      window.location.href = `mailto:?subject=${encodeURIComponent(title)}&body=${encodeURIComponent(message)}`;
    });
  });
  $("finding").append(form);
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
    const result = await api(`/${current}/review`, { method: "PATCH", body: JSON.stringify({ corrections }) });
    await openInvoice(current);
    const held = !$("risk").hidden && $("flags").querySelector("button");
    $("message").textContent = `Saved. ${corrections.length} field(s) corrected.` +
      (held ? " The invoice stays on hold until the risk flags are cleared."
        : result.status === "needs_review" ? " The invoice is still on hold." : "");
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

if (demo) {
  $("demo-label").hidden = false;
  $("edit-actions").hidden = true;
  $("reviewer-name").hidden = true;
}
if (demo || sessionStorage.getItem("apiKey")) run(loadList);
else show("login");
