// Support Inbox Copilot dashboard.
// Security note: email content is untrusted. Everything from the API is rendered
// with textContent / value via el(), never innerHTML.
"use strict";

const STATUS_LABELS = {
  READY_FOR_REVIEW: "Ready for review",
  NEEDS_HUMAN_REVIEW: "Needs human review",
  ESCALATE: "Escalate",
};
const STATUS_ICONS = { READY_FOR_REVIEW: ["good", "✓"], NEEDS_HUMAN_REVIEW: ["warning", "!"], ESCALATE: ["critical", "▲"] };
const PRIORITIES = ["URGENT", "HIGH", "MEDIUM", "LOW"];
const PLACEHOLDER_RE = /\[\[AGENT:[^\]]*\]\]/g;

const STATIC_MODE = document.querySelector('meta[name="sic-mode"]')?.content === "static";
const STATIC_DOWNLOADS = {
  json: "data/processed_emails.json",
  csv: "data/processed_emails.csv",
  summary: "data/processing_summary.json",
};
const STATUS_ORDER = { ESCALATE: 0, NEEDS_HUMAN_REVIEW: 1, READY_FOR_REVIEW: 2 };
const PRIORITY_RANK = { URGENT: 0, HIGH: 1, MEDIUM: 2, LOW: 3 };

const state = { summary: null, items: [], selected: null, filters: { status: "", category: "", priority: "", q: "" } };

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

// ---------------------------------------------------------------- data sources
// Server mode talks to the FastAPI backend. Static mode (GitHub Pages) loads the
// exported JSON once and applies the same filtering and ordering in the browser.

async function api(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) {
    const detail = await response.json().catch(() => ({}));
    throw new Error(detail.detail || `${response.status} ${response.statusText}`);
  }
  return response.json();
}

function toRow(email) {
  return {
    record_id: email.record_id,
    received_at: email.received_at,
    sender: email.sender,
    subject: email.subject,
    category: email.classification.category,
    category_label: email.classification.category_label,
    priority: email.priority.priority,
    status: email.review.status,
    ticket_id: email.ticket_match.ticket_id,
    risk_flags: email.risk.flags,
    has_issues: email.validation_issues.length > 0,
  };
}

function matchesQuery(email, q) {
  const haystack = [email.record_id, email.subject, email.body, email.sender.name, email.sender.email, email.ticket_match.ticket_id]
    .map((v) => v || "")
    .join(" ")
    .toLowerCase();
  return haystack.includes(q.toLowerCase());
}

function createApiSource() {
  return {
    summary: () => api("api/summary"),
    list: (filters) => {
      const params = new URLSearchParams();
      for (const [key, value] of Object.entries(filters)) if (value) params.set(key, value);
      return api(`api/emails?${params}`);
    },
    detail: (id) => api(`api/emails/${encodeURIComponent(id)}`),
    reprocess: () => api("api/process", { method: "POST" }),
  };
}

function createStaticSource() {
  let loaded = null;
  const load = () => {
    loaded ??= Promise.all([api(STATIC_DOWNLOADS.json), api(STATIC_DOWNLOADS.summary)]);
    return loaded;
  };
  return {
    summary: async () => (await load())[1],
    list: async (filters) => {
      let items = (await load())[0];
      if (filters.status) items = items.filter((e) => e.review.status === filters.status);
      if (filters.category) items = items.filter((e) => e.classification.category === filters.category);
      if (filters.priority) items = items.filter((e) => e.priority.priority === filters.priority);
      if (filters.q) items = items.filter((e) => matchesQuery(e, filters.q));
      items = [...items].sort(
        (a, b) =>
          (STATUS_ORDER[a.review.status] ?? 9) - (STATUS_ORDER[b.review.status] ?? 9) ||
          PRIORITY_RANK[a.priority.priority] - PRIORITY_RANK[b.priority.priority] ||
          a.position - b.position,
      );
      return { count: items.length, items: items.map(toRow) };
    },
    detail: async (id) => {
      const email = (await load())[0].find((e) => e.record_id === id);
      if (!email) throw new Error(`No processed email with id ${id}`);
      return email;
    },
    reprocess: null,
  };
}

const source = STATIC_MODE ? createStaticSource() : createApiSource();

function toast(message) {
  const node = document.getElementById("toast");
  node.textContent = message;
  node.classList.remove("hidden");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => node.classList.add("hidden"), 2600);
}

function statusPill(status) {
  return el("span", { class: `pill status-${status}` }, STATUS_LABELS[status] || status);
}
function priorityPill(priority) {
  return el("span", { class: `pill prio-${priority}` }, priority);
}
function formatDate(value) {
  if (!value) return "unknown time";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return `${value} (unparsed)`;
  return date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

// ---------------------------------------------------------------- summary

function renderSummary(summary) {
  const t = summary.totals;
  document.getElementById("generated-at").textContent =
    `Processed ${formatDate(summary.generated_at)} · ${summary.inputs.inbox_path} + ${summary.inputs.tickets_path}`;
  document.getElementById("kpi-total").textContent = t.processed;
  const ok = summary.reconciliation.every_input_has_result;
  const reconcile = document.getElementById("kpi-reconcile");
  reconcile.textContent = ok ? `All ${t.input_records} inbox records accounted for` : "Some inbox records have no result";
  reconcile.className = ok ? "kpi-sub" : "kpi-sub critical-text";
  document.getElementById("kpi-ready").textContent = t.ready_for_review;
  document.getElementById("kpi-needs").textContent = t.needs_human_review;
  document.getElementById("kpi-escalate").textContent = t.escalate;
  document.getElementById("kpi-matched").textContent = t.with_matched_ticket;
  document.getElementById("kpi-matched-sub").textContent = `${Math.round((100 * t.with_matched_ticket) / Math.max(t.processed, 1))}% of emails`;

  const categories = Object.entries(summary.by_category).map(([key, value]) => ({ key, label: summary.category_labels[key], value }));
  categories.sort((a, b) => b.value - a.value);
  renderBars("category", categories);
  renderBars("priority", PRIORITIES.map((p) => ({ key: p, label: p.charAt(0) + p.slice(1).toLowerCase(), value: summary.by_priority[p] || 0 })));

  const select = document.getElementById("filter-category");
  if (select.options.length === 1) {
    for (const c of categories) select.append(el("option", { value: c.key }, c.label));
  }
}

function renderBars(kind, rows) {
  const chart = document.getElementById(`${kind}-chart`);
  const table = document.querySelector(`#${kind}-table tbody`);
  chart.replaceChildren();
  table.replaceChildren();
  const max = Math.max(1, ...rows.map((r) => r.value));
  const total = rows.reduce((sum, r) => sum + r.value, 0);
  const tooltip = document.getElementById("tooltip");
  for (const row of rows) {
    const share = total ? Math.round((100 * row.value) / total) : 0;
    const active = state.filters[kind] === row.key;
    const button = el(
      "button",
      {
        class: `bar-row${active ? " active" : ""}`,
        type: "button",
        role: "listitem",
        "aria-label": `${row.label}: ${row.value} emails (${share}%). Click to filter.`,
        onclick: () => setFilter(kind, state.filters[kind] === row.key ? "" : row.key),
        onmousemove: (event) => {
          tooltip.textContent = `${row.label}: ${row.value} email${row.value === 1 ? "" : "s"} (${share}%)`;
          tooltip.style.left = `${event.clientX + 12}px`;
          tooltip.style.top = `${event.clientY + 12}px`;
          tooltip.classList.remove("hidden");
        },
        onmouseleave: () => tooltip.classList.add("hidden"),
      },
      el("span", { class: "bar-label" }, row.label),
      el("span", { class: "bar-track" }, el("span", { class: "bar-fill", style: `width:${(100 * row.value) / max}%;display:block` })),
      el("span", { class: "bar-value" }, row.value),
    );
    chart.append(button);
    table.append(el("tr", {}, el("td", {}, row.label), el("td", { class: "num" }, row.value)));
  }
}

// ---------------------------------------------------------------- list

async function loadList() {
  const data = await source.list(state.filters);
  state.items = data.items;
  renderList();
}

function renderList() {
  const list = document.getElementById("email-list");
  list.replaceChildren();
  document.getElementById("list-count").textContent = `${state.items.length} email${state.items.length === 1 ? "" : "s"}`;
  if (!state.items.length) {
    list.append(el("li", { class: "empty-state" }, "No emails match these filters."));
    return;
  }
  for (const item of state.items) {
    const sender = item.sender.name || item.sender.email || "Unknown sender";
    const li = el(
      "li",
      {
        class: `email-item${state.selected === item.record_id ? " selected" : ""}`,
        tabindex: "0",
        "data-id": item.record_id,
        onclick: () => selectEmail(item.record_id),
        onkeydown: (event) => { if (event.key === "Enter") selectEmail(item.record_id); },
      },
      el("div", { class: "email-item-top" }, el("span", { class: "email-sender" }, sender), statusPill(item.status)),
      el("div", { class: "email-subject" }, item.subject || "(no subject)"),
      el(
        "div",
        { class: "email-tags" },
        priorityPill(item.priority),
        el("span", { class: "pill" }, item.category_label),
        item.ticket_id ? el("span", { class: "pill" }, item.ticket_id) : el("span", { class: "pill" }, "no ticket"),
        item.risk_flags.map((flag) => el("span", { class: "pill risk" }, flag.replace("_", " "))),
        item.has_issues ? el("span", { class: "pill" }, "data issue") : null,
      ),
    );
    list.append(li);
  }
}

function setFilter(key, value) {
  state.filters[key] = value;
  const control = document.getElementById(`filter-${key}`);
  if (control) control.value = value;
  document.querySelectorAll(".kpi-status").forEach((btn) => btn.classList.toggle("active", btn.dataset.status === state.filters.status));
  if (state.summary) renderSummary(state.summary);
  loadList().catch((err) => toast(err.message));
}

// ---------------------------------------------------------------- detail

async function selectEmail(recordId) {
  state.selected = recordId;
  document.querySelectorAll(".email-item").forEach((node) => node.classList.toggle("selected", node.dataset.id === recordId));
  try {
    renderDetail(await source.detail(recordId));
  } catch (err) {
    toast(err.message);
  }
}

function section(title, ...children) {
  return el("section", { class: "detail-section" }, el("h3", {}, title), ...children);
}
function fullSection(title, ...children) {
  return el("section", { class: "detail-section full" }, el("h3", {}, title), ...children);
}

function renderReview(email) {
  const review = email.review;
  const [iconClass, icon] = STATUS_ICONS[review.status];
  const blocking = review.reasons.filter((r) => r.level !== "info");
  const info = review.reasons.filter((r) => r.level === "info");
  return el(
    "section",
    { class: "detail-section full" },
    el("h3", {}, "Review decision"),
    el(
      "div",
      { class: `review-box status-${review.status}` },
      el("div", { class: "review-title" }, el("span", { class: `status-icon ${iconClass}`, "aria-hidden": "true" }, icon), STATUS_LABELS[review.status]),
      el("div", {}, review.status === "READY_FOR_REVIEW" ? review.explanation : "Why human attention is needed:"),
      blocking.length
        ? el("ul", { class: "reason-list" }, blocking.map((r) => el("li", {}, el("span", { class: "reason-level" }, r.level), r.message)))
        : null,
      review.escalation_teams.length ? el("div", {}, el("strong", {}, "Route to: "), review.escalation_teams.join(", ")) : null,
      info.length ? el("ul", { class: "reason-list note" }, info.map((r) => el("li", {}, r.message))) : null,
    ),
  );
}

function renderOriginal(email) {
  const issues = email.validation_issues;
  return section(
    "Original email",
    el(
      "dl",
      { class: "kv" },
      el("dt", {}, "From"), el("dd", {}, `${email.sender.name || ""} <${email.sender.email || "missing"}>`),
      el("dt", {}, "Received"), el("dd", {}, formatDate(email.received_at)),
      el("dt", {}, "Message ID"), el("dd", {}, email.message_id || "(none)"),
      email.attachments.length ? [el("dt", {}, "Attachments"), el("dd", {}, email.attachments.join(", "))] : null,
    ),
    el("pre", { class: "email-original" }, email.body || "(empty body)"),
    issues.length
      ? el("ul", { class: "findings" }, issues.map((i) => el("li", { class: i.severity === "error" ? "critical-text" : "warning-text" }, `${i.severity}: ${i.message}`)))
      : null,
  );
}

function renderTicket(email) {
  const match = email.ticket_match;
  const t = match.ticket;
  const notes = match.notes.length ? el("ul", { class: "findings note" }, match.notes.map((n) => el("li", {}, n))) : null;
  if (!t) {
    return section(
      "Matched service ticket",
      el("p", { class: "warning-text" }, match.candidates.length ? `No single ticket chosen. Candidates: ${match.candidates.join(", ")}` : "No matching ticket found."),
      notes,
    );
  }
  return section(
    "Matched service ticket",
    el(
      "dl",
      { class: "kv" },
      el("dt", {}, "Ticket"), el("dd", {}, `${t.ticket_id} · matched by ${match.method.replace("_", " ")} (${Math.round(match.confidence * 100)}%)`),
      el("dt", {}, "Identity"), el("dd", { class: match.identity_verified ? "" : "critical-text" }, match.identity_verified ? "Sender matches ticket customer" : "Sender does NOT match ticket customer"),
      el("dt", {}, "Customer"), el("dd", {}, `${t.customer_name || "?"} <${t.customer_email || "?"}>`),
      el("dt", {}, "Status"), el("dd", {}, `${t.status} · priority ${t.priority || "?"}`),
      el("dt", {}, "Category"), el("dd", {}, t.category || "?"),
      el("dt", {}, "Order / product"), el("dd", {}, `${t.order_id || "–"} · ${t.product || "–"}`),
      el("dt", {}, "Refund"), el("dd", {}, t.refund_status === "none" ? "none" : `${t.refund_status}${t.refund_amount ? ` · $${t.refund_amount}` : ""}`),
      el("dt", {}, "Team"), el("dd", {}, t.assigned_team || "–"),
      el("dt", {}, "Updated"), el("dd", {}, formatDate(t.updated_at)),
      el("dt", {}, "Agent note"), el("dd", {}, t.last_agent_note || "–"),
    ),
    notes,
  );
}

function renderAnalysis(email) {
  const ex = email.extracted;
  const refs = [...ex.ticket_ids, ...ex.order_ids, ...ex.invoice_ids, ...ex.amounts.map((a) => `$${a}`), ...ex.error_codes, ...ex.firmware_versions.map((f) => `fw ${f}`), ...ex.serial_numbers];
  const findings = email.findings;
  const c = email.classification;
  return fullSection(
    "Analysis",
    el(
      "dl",
      { class: "kv" },
      el("dt", {}, "Category"), el("dd", {}, `${c.category_label} (${Math.round(c.confidence * 100)}% confidence)${c.secondary.length ? ` · also: ${c.secondary.join(", ")}` : ""}`),
      el("dt", {}, "Priority"), el("dd", {}, `${email.priority.priority} (score ${email.priority.score})`),
      el("dt", {}, "Sentiment"), el("dd", {}, email.risk.sentiment),
      el("dt", {}, "Risk flags"), el("dd", {}, email.risk.flags.length ? email.risk.flags.join(", ") : "none"),
      el("dt", {}, "Extracted"), el("dd", {}, refs.length ? el("span", { class: "chips" }, refs.map((r) => el("span", { class: "chip" }, r))) : "–"),
      ex.claims.length ? [el("dt", {}, "Customer claims"), el("dd", {}, ex.claims.join(", "))] : null,
    ),
    findings.length
      ? el("div", {}, el("strong", {}, "Missing or conflicting information"), el("ul", { class: "findings" }, findings.map((f) => el("li", { class: f.kind === "conflict" ? "critical-text" : "warning-text" }, `${f.kind}: ${f.message}`))))
      : el("p", { class: "note" }, "No missing or conflicting information detected."),
    el("details", { class: "why" }, el("summary", {}, "Why this category and priority?"),
      el("ul", {}, c.signals.slice(0, 12).map((s) => el("li", {}, s)), email.priority.reasons.map((r) => el("li", {}, `priority ${r}`)),
        email.risk.signals.map((s) => el("li", {}, `risk ${s.flag}: “${s.evidence}”`)))),
  );
}

function renderReply(email) {
  const reply = email.suggested_reply;
  const wrapper = el("section", { class: "detail-section full" });
  wrapper.append(el("div", { class: "reply-head" }, el("h3", {}, "Suggested reply (draft)"), el("span", { class: "pill" }, `generator: ${reply.generator}`)));
  if (!reply.reply_recommended) {
    wrapper.append(el("p", { class: "note" }, email.sender.email ? "No reply recommended: this looks like a promotional or unsolicited message." : "No reply possible: the record has no usable sender address."));
    return wrapper;
  }
  wrapper.append(el("div", { class: "reply-subject" }, el("strong", {}, "Subject: "), reply.subject));
  if (reply.placeholders.length) {
    wrapper.append(el("div", { class: "placeholder-warning" }, `Complete ${reply.placeholders.length} [[AGENT: …]] placeholder(s) before sending.`));
  }
  const editor = el("textarea", { class: "reply-editor", "aria-label": "Suggested reply draft (editable)", spellcheck: "true" });
  editor.value = reply.body;
  wrapper.append(editor);
  const copyBtn = el("button", {
    class: "btn",
    type: "button",
    onclick: async () => {
      const text = editor.value;
      if (PLACEHOLDER_RE.test(text)) {
        PLACEHOLDER_RE.lastIndex = 0;
        toast("Draft still contains [[AGENT]] placeholders.");
        return;
      }
      try {
        await navigator.clipboard.writeText(`Subject: ${reply.subject}\n\n${text}`);
        toast("Draft copied. Paste into your email client to review and send.");
      } catch {
        editor.select();
        toast("Copy blocked by the browser; the text is selected instead.");
      }
    },
  }, "Copy draft");
  wrapper.append(
    el("div", { class: "reply-actions" }, copyBtn,
      el("span", { class: "note" }, "Edits stay in your browser. This tool cannot send email."),
    ),
  );
  if (reply.guardrail_flags.length) {
    wrapper.append(el("details", { class: "why" }, el("summary", {}, `Guardrail notes (${reply.guardrail_flags.length})`), el("ul", {}, reply.guardrail_flags.map((f) => el("li", {}, f)))));
  }
  if (reply.facts_used.length) {
    wrapper.append(el("p", { class: "note" }, `Verified ticket facts used: ${reply.facts_used.join(", ")}`));
  }
  return wrapper;
}

function renderDetail(email) {
  const detail = document.getElementById("detail");
  const risk = email.risk.flags.map((f) => el("span", { class: "pill risk" }, f.replace("_", " ")));
  detail.replaceChildren(
    el(
      "header",
      { class: "detail-header" },
      el("h2", {}, email.subject || "(no subject)"),
      el("div", { class: "detail-meta" }, statusPill(email.review.status), priorityPill(email.priority.priority), el("span", { class: "pill" }, email.classification.category_label), risk, el("span", { class: "muted small" }, email.record_id)),
    ),
    el(
      "div",
      { class: "detail-body" },
      renderReview(email),
      renderOriginal(email),
      renderTicket(email),
      renderReply(email),
      renderAnalysis(email),
    ),
  );
}

// ---------------------------------------------------------------- wiring

async function refreshAll() {
  state.summary = await source.summary();
  renderSummary(state.summary);
  await loadList();
  if (state.selected && state.items.some((i) => i.record_id === state.selected)) {
    selectEmail(state.selected);
  } else if (state.items.length) {
    selectEmail(state.items[0].record_id);
  }
}

function wire() {
  let searchTimer;
  document.getElementById("search").addEventListener("input", (event) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => setFilter("q", event.target.value.trim()), 200);
  });
  for (const key of ["status", "category", "priority"]) {
    document.getElementById(`filter-${key}`).addEventListener("change", (event) => setFilter(key, event.target.value));
  }
  document.querySelectorAll(".kpi-status").forEach((btn) =>
    btn.addEventListener("click", () => setFilter("status", state.filters.status === btn.dataset.status ? "" : btn.dataset.status)),
  );
  document.getElementById("clear-filters").addEventListener("click", () => {
    document.getElementById("search").value = "";
    state.filters = { status: "", category: "", priority: "", q: "" };
    ["status", "category", "priority"].forEach((k) => { document.getElementById(`filter-${k}`).value = ""; });
    setFilter("q", "");
  });
  document.querySelectorAll(".table-toggle").forEach((btn) =>
    btn.addEventListener("click", () => {
      const target = btn.dataset.target;
      const table = document.getElementById(`${target}-table`);
      const chart = document.getElementById(`${target}-chart`);
      const showTable = table.classList.contains("hidden");
      table.classList.toggle("hidden", !showTable);
      chart.classList.toggle("hidden", showTable);
      btn.textContent = showTable ? "Show chart" : "Show table";
    }),
  );
  const reprocess = document.getElementById("reprocess");
  if (STATIC_MODE) {
    reprocess.classList.add("hidden");
    document.getElementById("static-banner").classList.remove("hidden");
    document.querySelectorAll("[data-download]").forEach((link) => {
      link.href = STATIC_DOWNLOADS[link.dataset.download];
      link.setAttribute("download", "");
    });
    return;
  }
  reprocess.addEventListener("click", async () => {
    reprocess.disabled = true;
    reprocess.textContent = "Processing…";
    try {
      await source.reprocess();
      await refreshAll();
      toast("Inbox reprocessed and output files regenerated.");
    } catch (err) {
      toast(`Reprocess failed: ${err.message}`);
    } finally {
      reprocess.disabled = false;
      reprocess.textContent = "Reprocess inbox";
    }
  });
}

wire();
refreshAll().catch((err) => {
  document.getElementById("detail").replaceChildren(el("div", { class: "empty-state critical-text" }, `Could not load results: ${err.message}`));
});
