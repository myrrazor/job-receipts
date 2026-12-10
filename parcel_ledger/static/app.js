"use strict";
const $ = (id) => document.getElementById(id);
const safe = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const cap = (value) => value.charAt(0).toUpperCase() + value.slice(1);
const stamp = (t) =>
  new Date(t * 1000).toLocaleTimeString("en-GB", {
    timeZone: "UTC",
    hour: "2-digit",
    minute: "2-digit",
  });
const when = (t) =>
  new Date(t * 1000).toLocaleDateString("en-GB", {
    timeZone: "UTC",
    day: "2-digit",
    month: "short",
  }) +
  " · " +
  stamp(t) +
  " UTC";
const badge = (state) =>
  '<span class="badge ' + safe(state) + '">' + safe(cap(state)) + "</span>";
let desk,
  manifest,
  selected = location.hash.slice(1),
  receipt,
  tab = "pages",
  expanded = null,
  receiptSerial = 0;
let overviewSerial = 0;
const recoveryKeys = new Map();
async function api(path, options) {
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) {
    const fault = new Error(
      result.error?.action || result.detail?.[0]?.msg || "The request failed.",
    );
    fault.detail = result.error;
    throw fault;
  }
  return result;
}
function showError(err) {
  $("error").textContent = err.message;
  $("error").hidden = false;
}
function drawMetrics() {
  const { available, held, charged, released } = desk.wallet;
  const figures = [
    [available, "available"],
    [held, "held"],
    [charged, "charged"],
    [released, "released"],
  ];
  $("metrics").innerHTML =
    "<strong>Wallet credits</strong>" +
    figures
      .map(
        ([amount, label]) =>
          "<span><strong>" + amount + "</strong> " + label + "</span>",
      )
      .join("");
}
function drawRuns() {
  const q = $("search").value.trim().toLowerCase();
  const runs = desk.jobs.filter((j) =>
    [j.name, j.id, j.status].some((v) => v.toLowerCase().includes(q)),
  );
  $("run-count").textContent = runs.length;
  $("run-list").innerHTML =
    runs
      .map(
        (j) =>
          '<button class="run ' +
          (selected === j.id ? "active" : "") +
          '" data-run="' +
          safe(j.id) +
          '" aria-pressed="' +
          (selected === j.id) +
          '"><span class="run-copy"><strong>' +
          safe(j.name) +
          "</strong><small>" +
          stamp(j.created) +
          " UTC · " +
          safe(j.id.slice(-6)) +
          (j.retryable_count ? " · " + j.retryable_count + " to recover" : "") +
          '</small></span><span class="run-state">' +
          badge(j.status) +
          "</span></button>",
      )
      .join("") ||
    '<p class="empty">' +
      (q ? "No matching receipts." : "Queue a job to see its receipt.") +
      "</p>";
}
function pageDetails(p) {
  const events = receipt.events.filter(
    (e) =>
      e.page === p.page && ["retry", "recovered", "failed"].includes(e.kind),
  );
  const evidence = events.map((e) => "<li>" + safe(e.note) + "</li>").join("");
  const records = p.records
    .map(
      (r) =>
        "<li><code>" +
        safe(r.sku) +
        "</code> · " +
        safe(r.product) +
        " · " +
        safe(
          new Intl.NumberFormat("en-US", {
            style: "currency",
            currency: r.currency,
          }).format(r.price_minor / 100),
        ) +
        "</li>",
    )
    .join("");
  return (
    '<div class="details"><strong>Source</strong> <code>' +
    safe(p.source) +
    "</code>" +
    (p.status === "delivered"
      ? ""
      : "<p>" + safe(p.resolution.reason) + "</p>") +
    "<ul>" +
    evidence +
    records +
    "</ul></div>"
  );
}
function pagesView() {
  return (
    '<div class="table-head" aria-hidden="true"><span>Page</span><span>Outcome</span><span>Attempts</span><span>Credits</span><span></span></div>' +
    receipt.pages
      .map((p) => {
        const movement =
          p.status === "failed"
            ? "1 released"
            : p.status === "delivered"
              ? "1 charged"
              : "1 held";
        return (
          '<div class="page-item"><button class="page-row" data-page="' +
          p.page +
          '" aria-expanded="' +
          (expanded === p.page) +
          '"><strong>' +
          "Page " +
          p.page +
          "</strong>" +
          badge(p.status) +
          '<span class="mono">' +
          p.attempts +
          '</span><span class="money ' +
          (p.status === "failed" ? "refund" : "") +
          '">' +
          movement +
          "</span>" +
          '<span class="chevron" aria-hidden="true">' +
          (expanded === p.page ? "⌄" : "›") +
          "</span>" +
          "</button>" +
          (expanded === p.page ? pageDetails(p) : "") +
          "</div>"
        );
      })
      .join("")
  );
}
function ledgerView() {
  return (
    '<div class="entries">' +
    receipt.ledger
      .map(
        (e) =>
          '<div class="entry"><small>' +
          stamp(e.at) +
          " UTC</small><strong>Page " +
          e.page +
          "</strong><span>" +
          {
            hold: "1 credit held",
            charge: "1 credit charged",
            release: "1 credit released",
          }[e.kind] +
          "</span></div>",
      )
      .join("") +
    "</div>"
  );
}
function traceView() {
  return (
    '<div class="entries">' +
    receipt.events
      .map(
        (e) =>
          '<div class="entry"><small>+' +
          (e.at - receipt.created).toFixed(2) +
          " s</small><strong>" +
          (e.page ? "Page " + e.page : "Run") +
          "</strong>" +
          safe(e.note) +
          "</div>",
      )
      .join("") +
    "</div>"
  );
}
function receiptURL(id) {
  const url = new URL("./v1/jobs/" + encodeURIComponent(id), document.baseURI);
  url.username = "";
  url.password = "";
  return url;
}
function receiptCommand(id) {
  // Quote the URL as one POSIX shell argument, including when the app directory contains an apostrophe.
  const url = receiptURL(id).href;
  const quoted = "'" + url.split("'").join("'\"'\"'") + "'";
  return "curl -fsS -- " + quoted;
}
function recoveryPanel(r) {
  const rec = r.recovery;
  if (!rec) return "";
  const links = [];
  if (rec.parent_id)
    links.push(
      '<button class="text-btn" data-linked="' +
        safe(rec.parent_id) +
        '">Source receipt ' +
        safe(rec.parent_id) +
        "</button>",
    );
  if (rec.generation > 1)
    links.push(
      '<button class="text-btn" data-linked="' +
        safe(rec.root_id) +
        '">Original receipt ' +
        safe(rec.root_id) +
        "</button>",
    );
  if (rec.child_id)
    links.push(
      '<button class="text-btn" data-linked="' +
        safe(rec.child_id) +
        '">Open recovery ' +
        safe(rec.child_id) +
        "</button>",
    );
  let html = links.length
    ? '<div class="lineage">' + links.join("  ") + "</div>"
    : "";
  if (rec.eligible_pages.length) {
    const pages = rec.eligible_pages;
    const count = rec.credit_quote;
    html +=
      '<div class="recovery"><div><strong>Recover ' +
      (pages.length === 1 ? "page " : "pages ") +
      pages.join(", ") +
      "</strong>" +
      "<p>Only pages with a temporary error will run again.</p></div>" +
      '<button type="button" class="primary" data-recover>Queue recovery · ' +
      count +
      " " +
      (count === 1 ? "credit" : "credits") +
      "</button>" +
      '<p id="recovery-message" role="alert" hidden></p></div>';
  }
  return html;
}
async function queueRecovery(button) {
  const parent = receipt.id;
  button.disabled = true;
  if (!recoveryKeys.has(parent))
    recoveryKeys.set(parent, "recovery-" + crypto.randomUUID());
  try {
    const result = await api(
      "./v1/jobs/" + encodeURIComponent(parent) + "/recover",
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": recoveryKeys.get(parent),
        },
        body: "{}",
      },
    );
    if (selected === parent) await selectRun(result.id);
    await refresh(true);
  } catch (error) {
    if (selected !== parent) return;
    if (error.detail?.code === "recovery_exists" && error.detail.job_id) {
      await selectRun(error.detail.job_id);
      await refresh(true);
      return;
    }
    const message = $("recovery-message");
    if (message) {
      message.hidden = false;
      message.textContent = error.message;
    }
    button.disabled = false;
  }
}
function drawReceipt() {
  if (!receipt) {
    $("receipt").innerHTML =
      '<p class="empty">Select a job to inspect its receipt.</p>';
    return;
  }
  const r = receipt;
  const count = r.pages.reduce((n, p) => n + p.records.length, 0);
  const eligible = r.recovery?.eligible_pages || [];
  const failed = r.pages.filter((p) => p.status === "failed");
  const firstFailed =
    failed.find((p) => !eligible.includes(p.page)) || failed[0];
  let issue = "";
  if (firstFailed && !r.recovery?.child_id) {
    const note = eligible.length
      ? eligible.includes(firstFailed.page)
        ? ""
        : "Page " +
          firstFailed.page +
          " returned " +
          firstFailed.code +
          " and is excluded from recovery."
      : r.next_action;
    if (note)
      issue =
        '<p class="issue">' +
        safe(note) +
        ' <button class="text-btn" data-review="' +
        firstFailed.page +
        '">Review page ' +
        firstFailed.page +
        "</button></p>";
  } else if (r.finished === null) {
    issue =
      '<p class="muted">Waiting for the worker. Updates appear automatically.</p>';
  }
  const tabs = [
    ["pages", "Pages"],
    ["ledger", "Credit entries"],
    ["trace", "Worker log"],
  ]
    .map(
      ([key, title]) =>
        '<button class="' +
        (tab === key ? "active" : "") +
        '" aria-pressed="' +
        (tab === key) +
        '" data-tab="' +
        key +
        '">' +
        title +
        "</button>",
    )
    .join("");
  $("receipt").innerHTML =
    '<div class="receipt-top"><div><div class="receipt-title"><h2>' +
    safe(r.name) +
    "</h2>" +
    badge(r.status) +
    "</div>" +
    '<div class="subline"><code>' +
    safe(r.id) +
    "</code><span>" +
    when(r.created) +
    (r.recovery?.parent_id
      ? "</span><span>Recovery " + r.recovery.generation
      : "") +
    "</span></div></div>" +
    '<div class="actions"><a href="' +
    safe(receiptURL(r.id).href) +
    '" target="_blank" rel="noopener">View JSON</a>' +
    '<button data-copy type="button">Copy curl</button><span id="copy-state" role="status"></span></div></div>' +
    '<input id="copy-fallback" class="copy-fallback" aria-label="Receipt curl command" readonly hidden>' +
    '<div class="summary"><span><b>' +
    r.totals.charge +
    "/" +
    r.pages.length +
    (r.pages.length === 1
      ? "</b> page delivered</span>"
      : "</b> pages delivered</span>") +
    "<span><b>" +
    count +
    "</b> products</span><span><b>" +
    r.totals.charge +
    (r.totals.charge === 1
      ? "</b> credit charged</span>"
      : "</b> credits charged</span>") +
    "<span><b>" +
    r.totals.release +
    "</b> released</span></div>" +
    issue +
    recoveryPanel(r) +
    '<nav class="tabs" aria-label="Receipt views">' +
    tabs +
    '</nav><div id="tabbody">' +
    { pages: pagesView, ledger: ledgerView, trace: traceView }[tab]() +
    "</div>";
}

async function copyReceipt() {
  const id = receipt.id;
  const command = receiptCommand(id);
  try {
    await navigator.clipboard.writeText(command);
    if (receipt?.id === id) $("copy-state").textContent = "Copied.";
  } catch {
    if (receipt?.id !== id) return;
    const input = $("copy-fallback");
    input.hidden = false;
    input.value = command;
    input.select();
    $("copy-state").textContent = "Copy the selected command.";
  }
}
async function readReceipt(force = false) {
  const serial = ++receiptSerial;
  if (!selected) {
    receipt = null;
    drawReceipt();
    return;
  }
  const data = await api("./v1/jobs/" + encodeURIComponent(selected));
  if (serial !== receiptSerial) return;
  if (force || JSON.stringify(data) !== JSON.stringify(receipt)) {
    receipt = data;
    drawReceipt();
  }
}
async function refresh(force = false) {
  const serial = ++overviewSerial;
  const data = await api("./v1/desk");
  if (serial !== overviewSerial) return;
  const changed = JSON.stringify(data) !== JSON.stringify(desk);
  desk = data;
  if (!selected) selected = data.jobs[0]?.id || "";
  if (changed || force) {
    drawMetrics();
    drawRuns();
  }
  await readReceipt(force);
  $("error").hidden = true;
}
async function selectRun(id) {
  selected = id;
  history.replaceState(null, "", "#" + id);
  tab = "pages";
  expanded = null;
  drawRuns();
  await readReceipt(true);
}
$("run-list").onclick = (e) => {
  const b = e.target.closest("[data-run]");
  if (b) selectRun(b.dataset.run).catch(showError);
};
$("receipt").onclick = (e) => {
  const b = e.target.closest(
    "[data-tab],[data-page],[data-copy],[data-review],[data-linked],[data-recover]",
  );
  if (!b) return;
  if (b.hasAttribute("data-recover")) {
    queueRecovery(b).catch(showError);
    return;
  }
  if (b.dataset.linked) {
    selectRun(b.dataset.linked).catch(showError);
    return;
  }
  if (b.hasAttribute("data-copy")) {
    copyReceipt();
    return;
  }
  if (b.dataset.review) {
    tab = "pages";
    expanded = Number(b.dataset.review);
    drawReceipt();
    $("receipt")
      .querySelector('[data-page="' + expanded + '"]')
      .focus();
    return;
  }
  if (b.dataset.tab) {
    tab = b.dataset.tab;
    drawReceipt();
    $("receipt")
      .querySelector('[data-tab="' + tab + '"]')
      .focus();
  }
  if (b.dataset.page) {
    const n = Number(b.dataset.page);
    expanded = expanded === n ? null : n;
    drawReceipt();
    $("receipt")
      .querySelector('[data-page="' + n + '"]')
      .focus();
  }
};
$("search").oninput = () => desk && drawRuns();
const scenarios = {
  interrupted: "Temporary outage on page 2",
  mixed: "Rate limit and removed page",
  clean: "All pages available",
  throttled: "One rate limit",
  outage: "Source offline",
};
function updateQuote() {
  const catalog = manifest.catalogs.find((c) => c.id === $("catalog").value);
  $("hold").textContent = catalog.pages + " credits";
  $("scenario-hint").textContent = manifest.scenarios[$("scenario").value];
}
$("new").onclick = async () => {
  try {
    if (!manifest) manifest = await api("./v1/catalogs");
    $("catalog").innerHTML = manifest.catalogs
      .map(
        (c) =>
          '<option value="' +
          c.id +
          '">' +
          safe(c.name) +
          " · " +
          c.pages +
          " pages</option>",
      )
      .join("");
    $("scenario").innerHTML = Object.keys(manifest.scenarios)
      .map(
        (s) => '<option value="' + s + '">' + safe(scenarios[s]) + "</option>",
      )
      .join("");
    $("request-key").value = "desk-" + crypto.randomUUID();
    $("form-error").textContent = "";
    updateQuote();
    $("new-dialog").showModal();
  } catch (e) {
    showError(e);
  }
};
$("catalog").onchange = $("scenario").onchange = updateQuote;
$("tools").onclick = () => $("tools-dialog").showModal();
document
  .querySelectorAll("[data-close]")
  .forEach((b) => (b.onclick = () => b.closest("dialog").close()));
$("new-form").onsubmit = async (e) => {
  e.preventDefault();
  const b = e.target.querySelector("[type=submit]");
  b.disabled = true;
  try {
    const result = await api("./v1/jobs", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "Idempotency-Key": $("request-key").value,
      },
      body: JSON.stringify({
        catalog: $("catalog").value,
        scenario: $("scenario").value,
      }),
    });
    selected = result.id;
    history.replaceState(null, "", "#" + selected);
    tab = "pages";
    expanded = null;
    $("new-dialog").close();
    await refresh(true);
  } catch (err) {
    $("form-error").textContent = err.message;
  } finally {
    b.disabled = false;
  }
};
async function tick() {
  try {
    await refresh();
  } catch (e) {
    showError(e);
  } finally {
    setTimeout(tick, 1400);
  }
}
tick();
