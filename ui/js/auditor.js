import { api } from "./api.js";
import { element, showMessage } from "./dom.js";
import { formatDate, t } from "./i18n.js";

function errorText(error) {
  if (error?.status === 401) return t("errorUnauthorized");
  if (error?.status === 403) return t("errorForbidden");
  if (error?.status === 404) return t("errorNotFound");
  if (error?.status === 429) return t("rateLimited", { seconds: error.retryAfter || "60" });
  return t("errorGeneric");
}

function pretty(value) {
  return JSON.stringify(value ?? {}, null, 2);
}

function detailRows(entries) {
  return element("dl", { className: "detail-list" }, entries.flatMap(([label, value]) => [
    element("dt", { textContent: label }),
    element("dd", { dir: "auto", textContent: value == null ? "—" : String(value) }),
  ]));
}

export async function renderAuditor(container) {
  const root = element("section", { className: "workspace stack" }, [
    element("header", { className: "section-heading" }, [
      element("div", {}, [
        element("p", { className: "eyebrow", textContent: t("auditorWorkspace") }),
        element("h1", { textContent: t("auditorTitle") }),
      ]),
    ]),
    element("p", { className: "notice notice-info", textContent: t("auditorPrivacyNotice") }),
  ]);
  const verification = element("section", { className: "panel stack" });
  const fairness = element("section", { className: "panel stack" });
  const ledger = element("section", { className: "panel stack" });
  const history = element("section", { className: "panel stack" });
  const checkpoints = element("section", { className: "panel stack" });
  const audit = element("section", { className: "panel stack" });
  root.append(verification, fairness, audit, checkpoints, ledger, history);
  container.replaceChildren(root);
  await Promise.all([
    loadVerification(verification),
    loadFairness(fairness),
    loadAuditLog(audit),
    loadCheckpoints(checkpoints),
    loadLedger(ledger),
    loadHistory(history),
  ]);
}

async function loadVerification(container) {
  container.replaceChildren(element("h2", { textContent: t("auditorChainVerification") }));
  try {
    const result = await api("/v1/auditor/audit-log/verify");
    container.append(
      element("div", { className: `notice ${result.valid ? "notice-success" : "notice-danger"}` }, [
        element("strong", { textContent: result.valid ? t("auditorChainValid") : t("auditorChainInvalid") }),
        element("p", { dir: "auto", textContent: result.message }),
      ]),
      detailRows([
        [t("auditorCheckedOrBadId"), result.checked_or_bad_id],
        [t("auditorLatestCheckpoint"), result.latest_checkpoint?.id],
        [t("auditorLatestAuditId"), result.latest_checkpoint?.last_audit_id],
        [t("auditorCheckpointAt"), result.latest_checkpoint?.created_at ? formatDate(result.latest_checkpoint.created_at) : null],
        [t("auditorChainHash"), result.latest_checkpoint?.chain_hash],
      ]),
    );
  } catch (error) {
    showMessage(container, errorText(error), "error");
  }
}

async function loadFairness(container) {
  container.replaceChildren(element("h2", { textContent: t("auditorFairness") }));
  try {
    const result = await api("/v1/auditor/fairness-aggregates");
    container.append(
      element("p", { className: "help-text", textContent: t("auditorKAnonNotice", { count: result.k_anonymity_min_cell }) }),
      element("div", { className: "metric-grid" }, [
        element("article", { className: "metric-card" }, [
          element("p", { className: "muted", textContent: t("auditorSystemDecisionViolations") }),
          element("strong", { textContent: String(result.system_terminal_decision_violations) }),
        ]),
        element("article", { className: "metric-card" }, [
          element("p", { className: "muted", textContent: t("auditorScoredApplications") }),
          element("strong", { textContent: String(result.total_scored_applications) }),
        ]),
      ]),
      element("pre", { className: "safe-data", dir: "auto", textContent: pretty({
        applications_by_status: result.applications_by_status,
        interviews_by_status: result.interviews_by_status,
        cv_score_distribution: result.cv_score_distribution,
      }) }),
    );
  } catch (error) {
    showMessage(container, errorText(error), "error");
  }
}

async function loadAuditLog(container) {
  const action = element("input", { maxLength: 120 });
  const entity = element("input", { maxLength: 120 });
  const actorRole = element("select", {}, [
    element("option", { value: "", textContent: t("auditorAllRoles") }),
    ...["candidate", "employee", "hr", "admin", "auditor", "system"].map((role) =>
      element("option", { value: role, textContent: t(`role${role[0].toUpperCase()}${role.slice(1)}`) })),
  ]);
  const feedback = element("div", { "aria-live": "polite", "aria-atomic": "true" });
  const results = element("div", { className: "stack" });
  let beforeId = null;
  const filterForm = element("form", { className: "form filter-form" }, [
    element("h2", { textContent: t("auditorAuditLog") }),
    element("div", { className: "form-row" }, [
      field(t("auditorAction"), action),
      field(t("auditorEntity"), entity),
      field(t("auditorActorRole"), actorRole),
    ]),
    element("button", { className: "button button-secondary", type: "submit", textContent: t("auditorApplyFilters") }),
  ]);
  const downloadLinks = element("div", { className: "card-actions" }, [
    element("a", { className: "button button-quiet button-small", href: "/v1/auditor/audit-log/export?fmt=json&limit=1000", textContent: t("auditorExportJson") }),
    element("a", { className: "button button-quiet button-small", href: "/v1/auditor/audit-log/export?fmt=ndjson&limit=1000", textContent: t("auditorExportNdjson") }),
  ]);
  const next = element("button", { className: "button button-secondary", type: "button", textContent: t("auditorNextPage"), hidden: true });

  async function fetchPage() {
    const params = new URLSearchParams({ limit: "50" });
    if (action.value.trim()) params.set("action", action.value.trim());
    if (entity.value.trim()) params.set("entity", entity.value.trim());
    if (actorRole.value) params.set("actor_role", actorRole.value);
    if (beforeId) params.set("before_id", String(beforeId));
    feedback.replaceChildren();
    results.replaceChildren(element("p", { className: "muted", textContent: t("loading") }));
    try {
      const result = await api(`/v1/auditor/audit-log?${params.toString()}`);
      const rows = result.items || [];
      results.replaceChildren(...(rows.length ? rows.map(auditCard) : [element("p", { className: "muted", textContent: t("auditorNoEntries") })]));
      beforeId = result.next_before_id;
      next.hidden = !beforeId;
    } catch (error) {
      showMessage(results, errorText(error), "error");
      next.hidden = true;
    }
  }
  filterForm.addEventListener("submit", (event) => {
    event.preventDefault();
    beforeId = null;
    void fetchPage();
  });
  next.addEventListener("click", () => void fetchPage());
  container.replaceChildren(filterForm, downloadLinks, feedback, results, next);
  await fetchPage();
}

function field(label, control) {
  return element("label", { className: "field" }, [
    element("span", { className: "field-label", textContent: label }),
    control,
  ]);
}

function auditCard(row) {
  return element("article", { className: "audit-row" }, [
    element("div", { className: "card-heading" }, [
      element("h3", { dir: "auto", textContent: row.action }),
      element("time", { className: "help-text", textContent: formatDate(row.ts) }),
    ]),
    detailRows([
      [t("auditorActor"), row.actor_pseudonym],
      [t("auditorActorRole"), row.actor_role],
      [t("auditorEntity"), row.entity],
      [t("auditorEntityId"), row.entity_id],
      [t("auditorPurpose"), row.purpose],
    ]),
    element("details", {}, [
      element("summary", { textContent: t("auditorAuditDetails") }),
      element("pre", { className: "safe-data", dir: "auto", textContent: pretty({
        details: row.details,
        prev_hash: row.prev_hash,
        row_hash: row.row_hash,
      }) }),
    ]),
  ]);
}

async function loadCheckpoints(container) {
  container.replaceChildren(element("h2", { textContent: t("auditorCheckpoints") }));
  try {
    const items = await api("/v1/auditor/checkpoints?limit=100");
    container.append(element("div", { className: "grid" }, items.length
      ? items.map((item) => element("article", { className: "card" }, [
        detailRows([
          [t("auditorCheckpointId"), item.id],
          [t("auditorLatestAuditId"), item.last_audit_id],
          [t("auditorCheckpointAt"), formatDate(item.created_at)],
        ]),
        element("pre", { className: "safe-data", dir: "ltr", textContent: item.chain_hash }),
      ]))
      : [element("p", { className: "muted", textContent: t("auditorNoCheckpoints") })]));
  } catch (error) {
    showMessage(container, errorText(error), "error");
  }
}

async function loadLedger(container) {
  container.replaceChildren(element("h2", { textContent: t("auditorDeletionLedger") }));
  try {
    const items = await api("/v1/auditor/deletion-ledger?limit=100");
    container.append(element("div", { className: "grid" }, items.length
      ? items.map((item) => element("article", { className: "card" }, [
        detailRows([
          [t("auditorLedgerId"), item.id],
          [t("auditorEntityType"), item.entity_type],
          [t("auditorDeletedAt"), formatDate(item.deleted_at)],
          [t("auditorReason"), item.reason],
        ]),
        element("pre", { className: "safe-data", dir: "ltr", textContent: item.entity_ref_hash }),
      ]))
      : [element("p", { className: "muted", textContent: t("auditorNoLedgerEntries") })]));
  } catch (error) {
    showMessage(container, errorText(error), "error");
  }
}

async function loadHistory(container) {
  const filter = element("select", {}, [
    element("option", { value: "", textContent: t("auditorAllEntityTypes") }),
    ...["application", "interview"].map((type) =>
      element("option", { value: type, textContent: t(`auditorEntityType${type[0].toUpperCase()}${type.slice(1)}`) })),
  ]);
  const results = element("div", { className: "grid" });
  const form = element("form", { className: "form-row" }, [
    field(t("auditorEntityType"), filter),
    element("button", { className: "button button-secondary", type: "submit", textContent: t("auditorApplyFilters") }),
  ]);
  async function fetchHistory() {
    results.replaceChildren(element("p", { className: "muted", textContent: t("loading") }));
    const query = filter.value ? `?entity_type=${encodeURIComponent(filter.value)}&limit=100` : "?limit=100";
    try {
      const items = await api(`/v1/auditor/status-history${query}`);
      results.replaceChildren(...(items.length ? items.map((item) => element("article", { className: "card" }, [
        element("h3", { dir: "auto", textContent: `${item.old_status} → ${item.new_status}` }),
        detailRows([
          [t("auditorEntityType"), item.entity_type],
          [t("auditorEntityId"), item.entity_id],
          [t("auditorActorRole"), item.actor_role],
          [t("auditorChangedAt"), formatDate(item.created_at)],
        ]),
        item.note ? element("p", { dir: "auto", textContent: item.note }) : null,
      ])) : [element("p", { className: "muted", textContent: t("auditorNoHistory") })]));
    } catch (error) {
      showMessage(results, errorText(error), "error");
    }
  }
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    void fetchHistory();
  });
  container.append(form, results);
  container.querySelector("h2")?.remove();
  container.prepend(element("h2", { textContent: t("auditorStatusHistory") }));
  await fetchHistory();
}
