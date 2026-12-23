import { api } from "./api.js";
import { createModal, element, showMessage, toast } from "./dom.js";
import { formatDate, t } from "./i18n.js";

const ROLES = ["candidate", "employee", "hr", "admin", "auditor"];

function errorText(error) {
  if (error?.status === 401) return t("errorUnauthorized");
  if (error?.status === 403) return t("errorForbidden");
  if (error?.status === 404) return t("errorNotFound");
  if (error?.status === 409) return t("errorConflict");
  if (error?.status === 422) return t("errorInvalidRequest");
  if (error?.status === 429) return t("rateLimited", { seconds: error.retryAfter || "60" });
  return t("errorGeneric");
}

function pretty(value) {
  return JSON.stringify(value ?? {}, null, 2);
}

function field(label, control, hint) {
  return element("label", { className: "field" }, [
    element("span", { className: "field-label", textContent: label }),
    control,
    hint ? element("span", { className: "help-text", textContent: hint }) : null,
  ]);
}

function section(title, content) {
  return element("section", { className: "panel stack" }, [
    element("h2", { textContent: title }),
    content,
  ]);
}

function roleOptions(selected) {
  return ROLES.map((role) => element("option", {
    value: role,
    selected: role === selected,
    textContent: t(`role${role[0].toUpperCase()}${role.slice(1)}`),
  }));
}

function showOneTimeSecret(title, value, note) {
  const content = element("div", { className: "stack" }, [
    element("p", { className: "notice notice-warning", textContent: note }),
    element("pre", { className: "safe-data", dir: "ltr", textContent: value }),
  ]);
  let secret = value;
  createModal({
    title,
    body: content,
    closeLabel: t("close"),
    onClose: () => { secret = ""; content.replaceChildren(); },
  });
}

export async function renderAdmin(container) {
  const root = element("section", { className: "workspace stack" }, [
    element("header", { className: "section-heading" }, [
      element("div", {}, [
        element("p", { className: "eyebrow", textContent: t("adminWorkspace") }),
        element("h1", { textContent: t("adminTitle") }),
      ]),
    ]),
    element("p", { className: "notice notice-warning", textContent: t("adminSeparationNotice") }),
  ]);
  const usersRegion = element("div", { className: "stack" });
  const assignmentRegion = element("div", { className: "stack" });
  const healthRegion = element("div", { className: "stack" });
  const queueRegion = element("div", { className: "stack" });
  const resultsRegion = element("div", { className: "stack" });
  const retentionRegion = element("div", { className: "stack" });
  const refreshUsers = () => loadUsers(usersRegion, refreshUsers);
  const refreshAssignments = () => loadAssignments(assignmentRegion, refreshUsers, refreshAssignments);
  root.append(
    section(t("adminUsers"), usersRegion),
    section(t("adminAssignments"), assignmentRegion),
    section(t("adminSecurity"), securityPanel()),
    section(t("adminHealth"), healthRegion),
    section(t("adminQueue"), queueRegion),
    section(t("adminEvaluation"), resultsRegion),
    section(t("adminRetention"), retentionRegion),
  );
  container.replaceChildren(root);

  await Promise.all([
    refreshUsers(),
    refreshAssignments(),
    loadHealth(healthRegion),
    loadQueue(queueRegion),
    loadEvaluation(resultsRegion),
    loadRetention(retentionRegion),
  ]);
}

async function loadUsers(container, refresh) {
  const createFeedback = element("div", { "aria-live": "polite", "aria-atomic": "true" });
  const fullName = element("input", { required: true, minLength: 2, maxLength: 200 });
  const email = element("input", { type: "email", required: true, autocomplete: "email" });
  const password = element("input", { type: "password", required: true, minLength: 10, maxLength: 128, autocomplete: "new-password" });
  const role = element("select", {}, roleOptions("employee"));
  const submit = element("button", { className: "button", type: "submit", textContent: t("adminCreateUser") });
  const form = element("form", { className: "form admin-create-user" }, [
    element("h3", { textContent: t("adminCreateUser") }),
    field(t("fullName"), fullName),
    field(t("email"), email),
    field(t("password"), password),
    field(t("adminRole"), role),
    submit,
    createFeedback,
  ]);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!form.reportValidity()) return;
    submit.disabled = true;
    try {
      await api("/v1/admin/users", {
        method: "POST",
        body: { full_name: fullName.value.trim(), email: email.value.trim(), password: password.value, role: role.value },
      });
      form.reset();
      toast(t("adminUserCreated"), "success");
      await refresh();
    } catch (error) {
      showMessage(createFeedback, errorText(error), "error");
    } finally {
      submit.disabled = false;
    }
  });

  try {
    const users = await api("/v1/admin/users?limit=200");
    const cards = users.map((user) => {
      const newRole = element("select", {}, roleOptions(user.role));
      const active = element("input", { type: "checkbox", checked: user.is_active });
      const feedback = element("div", { "aria-live": "polite", "aria-atomic": "true" });
      const save = element("button", { className: "button button-quiet button-small", type: "button", textContent: t("adminSaveUser") });
      save.addEventListener("click", async () => {
        save.disabled = true;
        try {
          await api(`/v1/admin/users/${encodeURIComponent(user.id)}/role`, {
            method: "PATCH",
            body: { role: newRole.value, is_active: active.checked },
          });
          toast(t("adminUserUpdated"), "success");
          await refresh();
        } catch (error) {
          showMessage(feedback, errorText(error), "error");
        } finally {
          save.disabled = false;
        }
      });
      return element("article", { className: "card admin-user-card" }, [
        element("div", { className: "card-heading" }, [
          element("h3", { dir: "auto", textContent: user.full_name }),
          element("span", { className: "status-pill", textContent: user.pseudonym }),
        ]),
        detailRows([
          [t("email"), user.email],
          [t("adminCreatedAt"), formatDate(user.created_at)],
          [t("adminMfaEnabled"), user.totp_enabled ? t("yes") : t("no")],
          [t("adminAssignedJobs"), (user.assigned_job_ids || []).join(", ") || "—"],
        ]),
        field(t("adminRole"), newRole),
        field(t("adminActive"), active),
        save,
        feedback,
      ]);
    });
    container.replaceChildren(
      form,
      element("div", { className: "grid" }, cards.length ? cards : [element("p", { className: "muted", textContent: t("adminNoUsers") })]),
    );
  } catch (error) {
    container.replaceChildren(form, element("p", { className: "banner banner-error", role: "alert", textContent: errorText(error) }));
  }
}

function detailRows(entries) {
  return element("dl", { className: "detail-list" }, entries.flatMap(([label, value]) => [
    element("dt", { textContent: label }),
    element("dd", { dir: "auto", textContent: value == null ? "—" : String(value) }),
  ]));
}

async function loadAssignments(container, refreshUsers, refreshAssignments) {
  const feedback = element("div", { "aria-live": "polite", "aria-atomic": "true" });
  const hrId = element("input", { required: true, placeholder: t("adminHrIdHint") });
  const jobId = element("input", { required: true, maxLength: 64 });
  const submit = element("button", { className: "button", type: "submit", textContent: t("adminAssign") });
  const form = element("form", { className: "form compact-form" }, [
    element("h3", { textContent: t("adminAssignHr") }),
    field(t("adminHrUserId"), hrId),
    field(t("adminJobId"), jobId),
    submit,
    feedback,
  ]);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!form.reportValidity()) return;
    submit.disabled = true;
    try {
      await api("/v1/admin/assignments", {
        method: "POST",
        body: { hr_user_id: hrId.value.trim(), job_id: jobId.value.trim() },
      });
      toast(t("adminAssignmentSaved"), "success");
      await refreshAssignments();
      await refreshUsers();
    } catch (error) {
      showMessage(feedback, errorText(error), "error");
    } finally {
      submit.disabled = false;
    }
  });
  try {
    const assignments = await api("/v1/admin/assignments");
    const cards = assignments.map((assignment) => {
      const remove = element("button", { className: "button button-danger button-small", type: "button", textContent: t("adminRemoveAssignment") });
      const rowFeedback = element("div", { "aria-live": "polite", "aria-atomic": "true" });
      remove.addEventListener("click", async () => {
        remove.disabled = true;
        try {
          await api(`/v1/admin/assignments/${encodeURIComponent(assignment.hr_user_id)}/${encodeURIComponent(assignment.job_id)}`, { method: "DELETE" });
          toast(t("adminAssignmentRemoved"), "success");
          await refreshAssignments();
          await refreshUsers();
        } catch (error) {
          showMessage(rowFeedback, errorText(error), "error");
        } finally {
          remove.disabled = false;
        }
      });
      return element("article", { className: "card" }, [
        detailRows([
          [t("adminHrPseudonym"), assignment.hr_pseudonym],
          [t("adminJobId"), assignment.job_id],
          [t("adminAssignedAt"), formatDate(assignment.assigned_at)],
        ]),
        remove,
        rowFeedback,
      ]);
    });
    container.replaceChildren(
      form,
      element("div", { className: "grid" }, cards.length ? cards : [element("p", { className: "muted", textContent: t("adminNoAssignments") })]),
    );
  } catch (error) {
    container.replaceChildren(form, element("p", { className: "banner banner-error", role: "alert", textContent: errorText(error) }));
  }
}

function securityPanel() {
  const feedback = element("div", { "aria-live": "polite", "aria-atomic": "true" });
  const setup = element("button", { className: "button button-secondary", type: "button", textContent: t("adminMfaSetup") });
  setup.addEventListener("click", async () => {
    setup.disabled = true;
    try {
      const result = await api("/v1/admin/mfa/setup", { method: "POST" });
      showOneTimeSecret(t("adminMfaSetup"), `${result.secret}\n\n${result.provisioning_uri}`, t("adminMfaSecretNotice"));
    } catch (error) {
      showMessage(feedback, errorText(error), "error");
    } finally {
      setup.disabled = false;
    }
  });
  const totp = element("input", { required: true, minLength: 6, maxLength: 12, autocomplete: "one-time-code", inputMode: "numeric" });
  const recoveryFeedback = element("div", { "aria-live": "polite", "aria-atomic": "true" });
  const regenerate = element("button", { className: "button button-danger", type: "submit", textContent: t("adminRegenerateRecovery") });
  const recoveryForm = element("form", { className: "form compact-form" }, [
    field(t("mfaCode"), totp),
    regenerate,
    recoveryFeedback,
  ]);
  recoveryForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!recoveryForm.reportValidity()) return;
    regenerate.disabled = true;
    try {
      const result = await api("/v1/admin/mfa/recovery-codes", {
        method: "POST",
        body: { totp_code: totp.value.trim() },
      });
      recoveryForm.reset();
      showOneTimeSecret(t("adminRecoveryCodes"), result.recovery_codes.join("\n"), t("adminRecoveryNotice"));
    } catch (error) {
      showMessage(recoveryFeedback, errorText(error), "error");
    } finally {
      regenerate.disabled = false;
    }
  });
  return element("div", { className: "stack" }, [
    element("p", { className: "help-text", textContent: t("adminMfaHelp") }),
    setup,
    recoveryForm,
    feedback,
  ]);
}

async function loadHealth(container) {
  try {
    const result = await api("/v1/admin/ops/health");
    container.replaceChildren(element("pre", { className: "safe-data", dir: "auto", textContent: pretty(result) }));
  } catch (error) {
    showMessage(container, errorText(error), "error");
  }
}

async function loadQueue(container) {
  const feedback = element("div", { "aria-live": "polite", "aria-atomic": "true" });
  const resultRegion = element("div", { className: "stack" });
  const rebuild = element("button", { className: "button button-secondary", type: "button", textContent: t("adminRebuildRag") });
  rebuild.addEventListener("click", async () => {
    rebuild.disabled = true;
    try {
      const result = await api("/v1/admin/rag/rebuild", { method: "POST" });
      toast(t("adminRagQueued", { id: result.job_id }), "success");
      await loadQueue(container);
    } catch (error) {
      showMessage(feedback, errorText(error), "error");
    } finally {
      rebuild.disabled = false;
    }
  });
  try {
    const result = await api("/v1/admin/ops/queue");
    resultRegion.replaceChildren(element("pre", { className: "safe-data", dir: "auto", textContent: pretty(result) }));
  } catch (error) {
    showMessage(resultRegion, errorText(error), "error");
  }
  container.replaceChildren(rebuild, feedback, resultRegion);
}

async function loadEvaluation(container) {
  try {
    const result = await api("/v1/admin/evaluation/results");
    const items = (result.items || []).map((item) => element("article", { className: "card" }, [
      element("h3", { dir: "auto", textContent: item.file || t("adminUnreadableResult") }),
      item.error
        ? element("p", { className: "banner banner-error", textContent: t("adminUnreadableResult") })
        : element("p", { className: "notice notice-info", textContent: item.disclaimer || t("adminSyntheticDisclaimer") }),
      detailRows([
        [t("adminEvaluationDate"), item.date],
        [t("adminEvaluationModel"), item.model],
        [t("adminSynthetic"), item.synthetic ? t("yes") : t("no")],
      ]),
      item.data ? element("details", {}, [
        element("summary", { textContent: t("adminEvaluationDetails") }),
        element("pre", { className: "safe-data", dir: "auto", textContent: pretty(item.data) }),
      ]) : null,
    ]));
    container.replaceChildren(
      element("p", { className: "notice notice-warning", textContent: t("adminSyntheticDisclaimer") }),
      element("div", { className: "grid" }, items.length ? items : [element("p", { className: "muted", textContent: t("adminNoResults") })]),
    );
  } catch (error) {
    showMessage(container, errorText(error), "error");
  }
}

async function loadRetention(container) {
  try {
    const result = await api("/v1/admin/retention/summary");
    container.replaceChildren(element("pre", { className: "safe-data", dir: "auto", textContent: pretty(result) }));
  } catch (error) {
    showMessage(container, errorText(error), "error");
  }
}
