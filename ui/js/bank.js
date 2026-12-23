import { api } from "./api.js";
import { element, showMessage, toast } from "./dom.js";
import { t } from "./i18n.js";

function errorText(error) {
  if (error?.status === 401) return t("errorUnauthorized");
  if (error?.status === 403) return t("errorForbidden");
  if (error?.status === 404) return t("errorNotFound");
  if (error?.status === 409) return t("errorConflict");
  if (error?.status === 422) return t("errorInvalidRequest");
  if (error?.status === 429) return t("rateLimited", { seconds: error.retryAfter || "60" });
  return t("errorGeneric");
}

function field(label, control, hint) {
  return element("label", { className: "field" }, [
    element("span", { className: "field-label", textContent: label }),
    control,
    hint ? element("span", { className: "help-text", textContent: hint }) : null,
  ]);
}

function pretty(value) {
  return JSON.stringify(value ?? {}, null, 2);
}

function anchorEditor(index) {
  const key = element("input", { required: true, minLength: 2, maxLength: 64, name: `anchor-key-${index}` });
  const labelEn = element("input", { required: true, minLength: 3, maxLength: 255, name: `anchor-label-en-${index}` });
  const labelAr = element("input", { required: true, minLength: 3, maxLength: 255, name: `anchor-label-ar-${index}`, dir: "auto" });
  const keywords = element("input", { name: `anchor-keywords-${index}`, dir: "auto" });
  return {
    node: element("fieldset", { className: "anchor-editor stack" }, [
      element("legend", { textContent: t("bankAnchor", { number: index + 1 }) }),
      field(t("bankAnchorKey"), key),
      field(t("bankAnchorLabelEn"), labelEn),
      field(t("bankAnchorLabelAr"), labelAr),
      field(t("bankAnchorKeywords"), keywords, t("bankKeywordsHint")),
    ]),
    value() {
      return {
        key: key.value.trim(),
        label_en: labelEn.value.trim(),
        label_ar: labelAr.value.trim(),
        keywords: keywords.value.split(",").map((item) => item.trim()).filter(Boolean),
      };
    },
  };
}

function statusButton(label, lifecycle, question, feedback, refresh) {
  const button = element("button", {
    className: "button button-quiet button-small",
    type: "button",
    textContent: label,
  });
  button.addEventListener("click", async () => {
    let reason = null;
    let majorFlaw = false;
    if (lifecycle === "retired") {
      reason = window.prompt(t("bankRetireReason"));
      if (reason === null) return;
      if (reason.trim().length < 1) {
        showMessage(feedback, t("bankReasonRequired"), "error");
        return;
      }
      majorFlaw = window.confirm(t("bankMajorFlawConfirm"));
    }
    button.disabled = true;
    try {
      const result = await api(`/v1/bank/${encodeURIComponent(question.id)}/lifecycle`, {
        method: "PATCH",
        body: { lifecycle, reason, major_flaw: majorFlaw },
      });
      if (result.suspended_sessions) {
        toast(t("bankSessionsSuspended", { count: result.suspended_sessions }), "warning");
      } else {
        toast(t("bankLifecycleUpdated"), "success");
      }
      await refresh();
    } catch (error) {
      showMessage(feedback, errorText(error), "error");
    } finally {
      button.disabled = false;
    }
  });
  return button;
}

function questionCard(question, feedback, refresh) {
  const actions = [];
  if (question.lifecycle === "draft") {
    actions.push(statusButton(t("bankSendReview"), "review", question, feedback, refresh));
  } else if (question.lifecycle === "review") {
    actions.push(statusButton(t("bankPublish"), "published", question, feedback, refresh));
  } else if (question.lifecycle === "published") {
    actions.push(statusButton(t("bankRetire"), "retired", question, feedback, refresh));
  }
  return element("article", { className: "card bank-question" }, [
    element("div", { className: "card-heading" }, [
      element("h3", { dir: "auto", textContent: question.code }),
      element("span", { className: "status-pill", textContent: t(`bankLifecycle${question.lifecycle[0].toUpperCase()}${question.lifecycle.slice(1)}`) }),
    ]),
    element("p", { className: "muted", dir: "auto", textContent: `${question.skill_key} · ${question.kind} · ${question.difficulty}` }),
    element("p", { dir: "auto", textContent: question.text_en }),
    element("p", { dir: "auto", textContent: question.text_ar }),
    question.missing_anchor_key
      ? element("p", { className: "notice notice-info", dir: "auto", textContent: t("bankTargetsAnchor", { key: question.missing_anchor_key }) })
      : null,
    element("details", {}, [
      element("summary", { textContent: t("bankRubricAnchors") }),
      element("pre", { className: "safe-data", dir: "auto", textContent: pretty(question.rubric_anchors) }),
    ]),
    question.retired_reason ? element("p", { className: "notice notice-warning", dir: "auto", textContent: question.retired_reason }) : null,
    element("p", { className: "help-text", textContent: `${t("bankVersion")}: ${question.version}` }),
    element("div", { className: "card-actions" }, actions),
  ]);
}

export async function renderBank(container) {
  const root = element("section", { className: "workspace stack" }, [
    element("header", { className: "section-heading" }, [
      element("div", {}, [
        element("p", { className: "eyebrow", textContent: t("hrWorkspace") }),
        element("h1", { textContent: t("bankTitle") }),
      ]),
    ]),
  ]);
  const feedback = element("div", { "aria-live": "polite", "aria-atomic": "true" });
  const content = element("div", { className: "stack" });
  root.append(
    element("p", { className: "muted", textContent: t("bankIntro") }),
    feedback,
    content,
  );
  container.replaceChildren(root);

  try {
    const dashboard = await api("/v1/hr/dashboard");
    const jobs = dashboard.assigned_jobs || [];
    if (!jobs.length) {
      content.append(element("p", { className: "notice notice-info", textContent: t("hrNoAssignedJobs") }));
      return;
    }
    const jobPicker = element("select", { "aria-label": t("bankChooseJob") },
      jobs.map((jobId) => element("option", { value: jobId, textContent: jobId })));
    const jobArea = element("section", { className: "stack" });
    content.append(field(t("bankChooseJob"), jobPicker), jobArea);
    async function loadJob() {
      jobArea.replaceChildren(element("p", { className: "muted", textContent: t("loading") }));
      try {
        const jobId = jobPicker.value;
        const [questions, coverage] = await Promise.all([
          api(`/v1/bank/${encodeURIComponent(jobId)}`),
          api(`/v1/bank/${encodeURIComponent(jobId)}/coverage`),
        ]);
        renderJob(jobArea, jobId, questions, coverage, feedback, loadJob);
      } catch (error) {
        showMessage(jobArea, errorText(error), "error");
      }
    }
    jobPicker.addEventListener("change", () => void loadJob());
    await loadJob();
  } catch (error) {
    showMessage(feedback, errorText(error), "error");
  }
}

function renderJob(container, jobId, questions, coverage, feedback, refresh) {
  const skillRows = Object.entries(coverage.skills || {}).map(([skillKey, counts]) =>
    element("article", { className: "metric-card" }, [
      element("h3", { dir: "auto", textContent: skillKey }),
      element("p", { textContent: t("bankPublishedPrimary", { count: counts.published_primary }) }),
      element("p", { textContent: t("bankPublishedFollowups", { count: counts.published_followup }) }),
      element("p", { textContent: t("bankPublishedAlternatives", { count: counts.published_alternative }) }),
      element("p", { textContent: t("bankDraftReview", { count: counts.draft_or_review }) }),
    ]));
  const coveragePanel = element("section", { className: "panel stack" }, [
    element("div", { className: "card-heading" }, [
      element("h2", { textContent: t("bankCoverage") }),
      element("span", {
        className: `status-pill ${coverage.ready_to_activate ? "status-ready" : "status-incomplete"}`,
        textContent: coverage.ready_to_activate ? t("bankReady") : t("bankNeedsWork"),
      }),
    ]),
    element("div", { className: "metric-grid" }, skillRows),
    coverage.errors?.length ? element("ul", { className: "error-list" }, coverage.errors.map((error) =>
      element("li", { dir: "auto", textContent: typeof error === "string" ? error : pretty(error) }))) : null,
  ]);

  const kind = element("select", {}, ["primary", "alternative", "followup"].map((item) =>
    element("option", { value: item, textContent: t(`bankKind${item[0].toUpperCase()}${item.slice(1)}`) })));
  const skill = element("select", {}, Object.keys(coverage.skills || {}).map((item) =>
    element("option", { value: item, textContent: item })));
  const code = element("input", { required: true, minLength: 3, maxLength: 64 });
  const domain = element("input", { value: "general", maxLength: 100 });
  const level = element("input", { value: "mid", maxLength: 32 });
  const difficulty = element("select", {}, ["easy", "medium", "hard"].map((item) =>
    element("option", { value: item, textContent: t(`bankDifficulty${item[0].toUpperCase()}${item.slice(1)}`) })));
  const parentId = element("input", { maxLength: 64, placeholder: t("bankParentIdHint") });
  const missingAnchor = element("input", { maxLength: 64 });
  const english = element("textarea", { required: true, minLength: 8, dir: "auto" });
  const arabic = element("textarea", { required: true, minLength: 8, dir: "auto" });
  const anchors = Array.from({ length: 4 }, (_, index) => anchorEditor(index));
  const anchorGroup = element("div", { className: "anchor-grid" }, anchors.map((anchor) => anchor.node));
  const createFeedback = element("div", { "aria-live": "polite", "aria-atomic": "true" });
  const createButton = element("button", { className: "button", type: "submit", textContent: t("bankCreateQuestion") });
  const createForm = element("form", { className: "form bank-create-form" }, [
    element("h2", { textContent: t("bankCreateTitle") }),
    field(t("bankCode"), code),
    field(t("bankSkill"), skill),
    field(t("bankKind"), kind),
    element("div", { className: "form-row" }, [
      field(t("bankDomain"), domain),
      field(t("bankLevel"), level),
      field(t("bankDifficulty"), difficulty),
    ]),
    field(t("bankParentQuestionId"), parentId),
    field(t("bankMissingAnchorField"), missingAnchor),
    field(t("bankQuestionEn"), english),
    field(t("bankQuestionAr"), arabic),
    element("p", { className: "notice notice-warning", textContent: t("bankSecretRubricNotice") }),
    anchorGroup,
    createButton,
    createFeedback,
  ]);
  createForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!createForm.reportValidity()) return;
    createButton.disabled = true;
    try {
      await api("/v1/bank", {
        method: "POST",
        body: {
          code: code.value.trim(),
          job_id: jobId,
          domain: domain.value.trim() || "general",
          level: level.value.trim() || "mid",
          skill_key: skill.value,
          difficulty: difficulty.value,
          kind: kind.value,
          parent_question_id: parentId.value.trim() || null,
          missing_anchor_key: missingAnchor.value.trim() || null,
          text_en: english.value.trim(),
          text_ar: arabic.value.trim(),
          rubric_anchors: kind.value === "primary" ? anchors.map((anchor) => anchor.value()) : [],
        },
      });
      toast(t("bankQuestionCreated"), "success");
      createForm.reset();
      updateAnchorVisibility();
      await refresh();
    } catch (error) {
      showMessage(createFeedback, errorText(error), "error");
    } finally {
      createButton.disabled = false;
    }
  });
  function updateAnchorVisibility() {
    anchorGroup.hidden = kind.value !== "primary";
    for (const control of anchorGroup.querySelectorAll("input")) {
      control.required = kind.value === "primary" && control.name.startsWith("anchor-") && !control.name.includes("keywords");
    }
  }
  kind.addEventListener("change", updateAnchorVisibility);
  updateAnchorVisibility();

  const plannerQuestion = element("textarea", { required: true, minLength: 2, maxLength: 1000, dir: "auto" });
  const plannerAnswer = element("div", { className: "panel stack", "aria-live": "polite", "aria-atomic": "true" });
  const plannerButton = element("button", { className: "button button-secondary", type: "submit", textContent: t("bankAskPlanner") });
  const plannerForm = element("form", { className: "form" }, [
    element("h2", { textContent: t("bankPlannerTitle") }),
    element("p", { className: "help-text", textContent: t("bankPlannerScope") }),
    field(t("policyQuestion"), plannerQuestion),
    plannerButton,
  ]);
  plannerForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!plannerForm.reportValidity()) return;
    plannerButton.disabled = true;
    plannerAnswer.replaceChildren(element("p", { className: "muted", textContent: t("loading") }));
    try {
      const result = await api("/v1/rag/question-bank", {
        method: "POST",
        body: { job_id: jobId, question: plannerQuestion.value.trim() },
      });
      plannerAnswer.replaceChildren(
        element("p", { className: "eyebrow", textContent: result.found ? t("policySupported") : t("policyNotFound") }),
        element("p", { dir: "auto", textContent: result.answer || t("policyNotFound") }),
        element("pre", { className: "safe-data", dir: "auto", textContent: pretty(result.sources || []) }),
      );
    } catch (error) {
      showMessage(plannerAnswer, errorText(error), "error");
    } finally {
      plannerButton.disabled = false;
    }
  });

  const questionGrid = element("div", { className: "grid" }, questions.length
    ? questions.map((question) => questionCard(question, feedback, refresh))
    : [element("p", { className: "muted", textContent: t("bankNoQuestions") })]);
  container.replaceChildren(
    coveragePanel,
    createForm,
    element("section", { className: "panel stack" }, [plannerForm, plannerAnswer]),
    element("section", { className: "stack" }, [
      element("h2", { textContent: t("bankQuestions") }),
      questionGrid,
    ]),
  );
}
