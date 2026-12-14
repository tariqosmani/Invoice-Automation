// Everything from an invoice is written with textContent or .value, never as HTML.
const $ = (id) => document.getElementById(id);
const FIELDS = [
  "vendor_name", "invoice_number", "invoice_type", "issue_date", "due_date", "currency",
  "subtotal", "tax_total", "grand_total", "po_number", "payment_terms", "vendor_tax_id",
  "vendor_bank_iban", "vendor_bank_account", "vendor_bank_swift", "vendor_email", "customer_name",
];
const LOW = 0.8;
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
  for (const id of ["login", "list", "detail"]) $(id).hidden = id !== view;
  $("back").hidden = view !== "detail";
  $("signout").hidden = view === "login";
}

async function api(path, options = {}) {
  const response = await fetch("/api/v1/invoices" + path, {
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

async function openInvoice(id) {
  const [invoice, log] = await Promise.all([api("/" + id), api(`/${id}/log`)]);
  current = id;
  const data = invoice.extracted_data || {};
  $("title").textContent = data.vendor_name || invoice.original_filename;
  $("state").textContent =
    `Status: ${invoice.status.replace("_", " ")}. Approval: ${invoice.approval_status.replaceAll("_", " ")}. ` +
    `Confidence: ${invoice.confidence_score === null ? "-" : Math.round(invoice.confidence_score * 100) + "%"}`;

  const reasons = log.filter((entry) =>
    ["failed", "needs_review"].includes(entry.status) ||
    ["validation", "po_matching"].includes(entry.step)).map((entry) => `${entry.step}: ${entry.message}`);
  if (invoice.error_message) reasons.push(invoice.error_message);
  if (invoice.is_duplicate) reasons.push("Marked as a duplicate");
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

  const decided = ["approved", "rejected"].includes(invoice.approval_status);
  $("approve").disabled = decided || invoice.status !== "done";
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
    $("message").textContent = `Saved. ${corrections.length} field(s) corrected.`;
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
