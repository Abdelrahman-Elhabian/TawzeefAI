import { api, makeIdempotencyKey } from "./api.js";
import { ensureCsrfToken, getUser } from "./auth.js";
import { element, showMessage, toast } from "./dom.js";
import { currentLocale, formatDate, t } from "./i18n.js";

const CV_ERROR_KEYS = {
  empty_file: "cvErrorEmpty",
  corrupt_pdf: "cvErrorCorrupt",
  wrong_file_type: "cvErrorWrongType",
  unsupported_extension: "cvErrorExtension",
  password_protected: "cvErrorPassword",
  no_text_layer: "cvErrorNoText",
  too_large: "cvErrorTooLarge",
};

const STATUS_KEYS = {
  applied: "applicationStatusApplied",
  parsed: "applicationStatusParsed",
  screened: "applicationStatusScreened",
  shortlisted: "applicationStatusShortlisted",
  interview_scheduled: "applicationStatusInterviewScheduled",
  interview_in_progress: "applicationStatusInterviewInProgress",
  hired: "applicationStatusHired",
  rejected: "applicationStatusRejected",
  withdrawn: "applicationStatusWithdrawn",
  parse_failed: "applicationStatusParseFailed",
  cv_rejected: "applicationStatusCvRejected",
};

function statusLabel(status) {
  return t(STATUS_KEYS[status] || "status");
}

function field(labelKey, name, type = "text", options = {}) {
  const control = element(type === "textarea" ? "textarea" : "input", {
    id: `${name}-field`,
    name,
    type: type === "textarea" ? undefined : type,
    required: Boolean(options.required),
    accept: options.accept,
    min: options.min,
    max: options.max,
    maxlength: options.maxlength,
    minlength: options.minlength,
    autocomplete: options.autocomplete,
    placeholder: options.placeholder,
    rows: options.rows,
    dir: options.dir,
  });
  return {
    control,
    wrapper: element("div", { className: "field" }, [
      element("label", { for: control.id, textContent: t(labelKey) }),
      control,
      options.help ? element("span", { className: "help-text", textContent: options.help }) : null,
    ]),
  };
}

function button(labelKey, className = "button", type = "button") {
  return element("button", { className, type, textContent: t(labelKey) });
}

function bullets(items) {
  return element("ul", {}, items.map((item) => element("li", { dir: "auto", textContent: item })));
}

function errorText(error) {
  if (CV_ERROR_KEYS[error.code]) return t(CV_ERROR_KEYS[error.code]);
  if (error.code === "csrf_token_unavailable") return t("errorUnauthorized");
  if (error.status === 401) return t("errorUnauthorized");
  if (error.status === 403) return t("errorForbidden");
  if (error.status === 404) return t("errorNotFound");
  if (error.status === 409) return t("errorConflict");
  if (error.status === 413) return t("errorUploadTooLarge");
  if (error.status === 422) return t("errorInvalidRequest");
  if (error.status === 429) {
    const seconds = Number(error.retryAfter || error.detail?.retry_after || 0);
    return t("rateLimited", { seconds: Math.max(1, seconds) });
  }
  if (error instanceof TypeError || error.name === "TypeError") return t("errorNetwork");
  return t("errorGeneric");
}

function bookingErrorText(error) {
  const detail = error?.detail;
  if (typeof detail === "string") {
    if (detail.startsWith("application transition ") && detail.endsWith(" -> interview is not allowed")) {
      return t("applicationInterviewPrerequisite");
    }
    return detail;
  }
  if (detail && typeof detail === "object") {
    if (typeof detail.message === "string") return detail.message;
    if (typeof detail.code === "string") return detail.code;
  }
  return errorText(error);
}

async function prepareMutation(feedback) {
  const ready = await ensureCsrfToken();
  if (!ready) showMessage(feedback, t("errorUnauthorized"), "warning");
  return ready;
}

export async function renderJobs(root, route, { navigate }) {
  root.replaceChildren(
    element("section", { className: "stack" }, [
      element("div", { className: "section-heading" }, [
        element("div", {}, [
          element("p", { className: "eyebrow", textContent: "TawzeefAI" }),
          element("h1", { textContent: route.jobId ? t("jobDetails") : t("jobsTitle") }),
          element("p", { className: "muted", textContent: t("jobsIntro") }),
        ]),
      ]),
      element("div", { className: "grid", id: "job-results" }, [
        element("p", { className: "muted", textContent: t("loading") }),
      ]),
    ]),
  );
  const results = root.querySelector("#job-results");

  try {
    if (route.jobId) {
      const job = await api(`/v1/jobs/${encodeURIComponent(route.jobId)}`);
      const content = [
        element("p", { className: "eyebrow", textContent: job.department || "" }),
        element("h1", { dir: "auto", textContent: job.title || "" }),
      ];
      if (job.title_ar) content.push(element("p", { lang: "ar", dir: "auto", textContent: job.title_ar }));
      content.push(
        element("p", { className: "muted", textContent: `${t("seniority")}: ${job.seniority || ""}` }),
        element("p", { className: "muted", textContent: `${t("yearsExperience")}: ${t("years", { count: job.min_years || 0 })}` }),
        element("h2", { textContent: t("jobDetails") }),
        element("p", { dir: "auto", textContent: job.spec?.description_text || "" }),
        element("h2", { textContent: t("responsibilities") }),
        bullets(job.spec?.responsibilities || []),
        element("h2", { textContent: t("mustHave") }),
        bullets((job.spec?.must_have || []).map((skill) => typeof skill === "string" ? skill : skill.skill)),
        element("h2", { textContent: t("interviewSkills") }),
        bullets((job.interview_skills || []).map((skill) => {
          const label = currentLocale() === "ar" ? skill.label_ar : skill.label_en;
          return `${label || skill.skill_key} · ${Math.round((skill.weight || 0) * 100)}%`;
        })),
      );
      if (job.public_faq?.length) {
        content.push(element("h2", { textContent: t("publicFaq") }));
        for (const faq of job.public_faq) {
          content.push(element("details", {}, [
            element("summary", { dir: "auto", textContent: currentLocale() === "ar" ? faq.question_ar : faq.question_en }),
            element("p", { dir: "auto", textContent: currentLocale() === "ar" ? faq.answer_ar : faq.answer_en }),
          ]));
        }
      }

      const consent = element("input", { id: "cv-consent", type: "checkbox", required: true });
      const applyError = element("div", { "aria-live": "polite" });
      const apply = button("apply");
      const applyBox = element("section", { className: "panel stack" }, [
        element("h2", { textContent: t("apply") }),
        element("div", { className: "checkbox-row" }, [
          consent,
          element("label", { for: "cv-consent", textContent: t("applicationConsent") }),
        ]),
        applyError,
        apply,
      ]);
      apply.addEventListener("click", async () => {
        applyError.replaceChildren();
        if (!consent.checked) {
          showMessage(applyError, t("consentRequired"), "error");
          consent.focus();
          return;
        }
        apply.disabled = true;
        try {
          if (!getUser()) {
            showMessage(applyError, t("applyRequiresAccount"), "warning");
            applyError.append(element("a", { href: "#/register", textContent: t("register") }));
            return;
          }
          if (!await prepareMutation(applyError)) return;
          const created = await api("/v1/applications", {
            method: "POST",
            body: { job_id: job.job_id, consent_cv_processing: true, notice_version: "1.0" },
            idempotencyKey: makeIdempotencyKey(),
          });
          toast(t("applicationCreated"), "success");
          navigate(`#/applications/${encodeURIComponent(created.id)}`);
        } catch (error) {
          showMessage(
            applyError,
            error.code === "already_applied_to_job" ? t("applicationAlreadyApplied") : errorText(error),
            "error",
          );
        } finally {
          apply.disabled = false;
        }
      });

      results.className = "stack";
      results.replaceChildren(element("article", { className: "panel stack" }, [...content, applyBox]));
      return;
    }

    const jobs = await api("/v1/jobs");
    if (!Array.isArray(jobs) || jobs.length === 0) {
      results.replaceChildren(element("p", { className: "notice", textContent: t("noJobs") }));
      return;
    }
    results.replaceChildren(...jobs.map((job) => {
      const card = element("article", { className: "card" }, [
        element("p", { className: "eyebrow", textContent: job.department || "" }),
        element("h2", { dir: "auto", textContent: job.title || t("details") }),
        job.title_ar ? element("p", { lang: "ar", dir: "auto", textContent: job.title_ar }) : null,
        element("p", { className: "muted", dir: "auto", textContent: job.description_text || "" }),
        element("div", { className: "card-actions" }, [
          element("button", { className: "button button-secondary", type: "button", textContent: t("details") }),
        ]),
      ]);
      card.querySelector("button").addEventListener("click", () => navigate(`#/jobs/${encodeURIComponent(job.job_id)}`));
      return card;
    }));
  } catch (error) {
    showMessage(results, errorText(error), "error");
  }
}

export async function renderApplications(root, route, { navigate }) {
  if (route.applicationId) {
    await renderApplicationDetail(root, route.applicationId, { navigate });
    return;
  }
  root.replaceChildren(
    element("section", { className: "stack" }, [
      element("div", { className: "section-heading" }, [
        element("div", {}, [
          element("p", { className: "eyebrow", textContent: "TawzeefAI" }),
          element("h1", { textContent: t("applicationsTitle") }),
        ]),
      ]),
      element("div", { id: "application-list", className: "grid" }, [
        element("p", { className: "muted", textContent: t("loading") }),
      ]),
    ]),
  );
  const list = root.querySelector("#application-list");
  try {
    const applications = await api("/v1/applications/mine");
    if (!Array.isArray(applications) || applications.length === 0) {
      list.replaceChildren(element("p", { className: "notice", textContent: t("noApplications") }));
      return;
    }
    list.replaceChildren(...applications.map((application) => {
      const card = element("article", { className: "card" }, [
        element("h2", { textContent: application.job_id }),
        element("span", { className: "status-pill", textContent: statusLabel(application.status) }),
        element("p", { className: "muted", textContent: `${t("created")}: ${formatDate(application.created_at)}` }),
        element("div", { className: "card-actions" }, [
          element("button", { className: "button button-secondary", type: "button", textContent: t("openApplication") }),
        ]),
      ]);
      card.querySelector("button").addEventListener("click", () => navigate(`#/applications/${encodeURIComponent(application.id)}`));
      return card;
    }));
  } catch (error) {
    showMessage(list, errorText(error), "error");
  }
}

async function renderApplicationDetail(root, applicationId, { navigate }) {
  root.replaceChildren(element("p", { className: "muted", textContent: t("loading") }));
  try {
    const [application, timeline] = await Promise.all([
      api(`/v1/applications/${encodeURIComponent(applicationId)}`),
      api(`/v1/applications/${encodeURIComponent(applicationId)}/status`),
    ]);
    const statusItems = (timeline.history || []).map((entry) => element("li", { className: "timeline-item" }, [
      element("span", { className: "timeline-dot", "aria-hidden": "true" }),
      element("span", { className: "timeline-copy" }, [
        element("strong", { textContent: statusLabel(entry.status) }),
        element("time", { className: "muted", datetime: entry.created_at, textContent: formatDate(entry.created_at) }),
      ]),
    ]));
    const timelineCard = element("section", { className: "panel stack" }, [
      element("h2", { textContent: t("timeline") }),
      element("p", { className: "muted", textContent: t("publicStatusesOnly") }),
      element("ol", { className: "timeline" }, statusItems),
    ]);
    const cvCard = createCvPanel(application);
    const scheduling = createSchedulingPanel(application, navigate);
    root.replaceChildren(element("section", { className: "stack" }, [
      element("div", { className: "section-heading" }, [
        element("div", {}, [
          element("p", { className: "eyebrow", textContent: t("applicationTitle") }),
          element("h1", { textContent: application.job_id }),
          element("span", { className: "status-pill", textContent: statusLabel(application.status) }),
        ]),
        element("button", { className: "button button-secondary", type: "button", textContent: t("back") }),
      ]),
      timelineCard,
      cvCard,
      scheduling,
    ]));
    root.querySelector(".section-heading button").addEventListener("click", () => navigate("#/applications"));
  } catch (error) {
    showMessage(root, errorText(error), "error");
  }
}

function createCvPanel(application) {
  const message = element("div", { "aria-live": "polite" });
  const file = field("chooseCv", "cv-file", "file", {
    accept: ".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    required: true,
  });
  const upload = button("uploadCv", "button", "submit");
  const uploadForm = element("form", { className: "form" }, [file.wrapper, message, upload]);
  uploadForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    message.replaceChildren();
    const selected = file.control.files?.[0];
    if (!selected) {
      showMessage(message, t("cvErrorEmpty"), "error");
      return;
    }
    upload.disabled = true;
    try {
      if (!await prepareMutation(message)) return;
      const formData = new FormData();
      formData.append("file", selected, selected.name);
      await api(`/v1/applications/${encodeURIComponent(application.id)}/cv`, {
        method: "PUT",
        formData,
      });
      showMessage(message, t("uploadQueued"), "success");
    } catch (error) {
      const code = error.detail && typeof error.detail === "object" ? error.detail.code : error.code;
      const errorKey = CV_ERROR_KEYS[code];
      const messageText = errorKey
        ? t(errorKey)
        : error.status === 422
          ? t("cvErrorUnknown")
          : errorText(error);
      showMessage(message, messageText, "error");
    } finally {
      upload.disabled = false;
    }
  });

  const skills = field("skills", "manual-skills");
  const years = field("experienceYears", "manual-years", "number", { min: "0", max: "50" });
  const jobTitle = field("jobTitle", "manual-title");
  const summary = field("summary", "manual-summary", "textarea", {
    required: true,
    maxlength: "8000",
    minlength: "20",
    help: t("summaryHint"),
    dir: "auto",
  });
  const degree = field("degree", "manual-degree");
  const fieldOfStudy = field("fieldOfStudy", "manual-field");
  const projects = field("projects", "manual-projects", "textarea", { maxlength: "4000", dir: "auto" });
  const manualMessage = element("div", { "aria-live": "polite" });
  const manualSubmit = button("submitManual", "button button-secondary", "submit");
  const manualForm = element("form", { className: "form" }, [
    skills.wrapper,
    element("div", { className: "form-row" }, [years.wrapper, jobTitle.wrapper]),
    summary.wrapper,
    element("div", { className: "form-row" }, [degree.wrapper, fieldOfStudy.wrapper]),
    projects.wrapper,
    manualMessage,
    manualSubmit,
  ]);
  manualForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    manualMessage.replaceChildren();
    manualSubmit.disabled = true;
    try {
      if (!await prepareMutation(manualMessage)) return;
      await api(`/v1/applications/${encodeURIComponent(application.id)}/cv/manual`, {
        method: "POST",
        body: {
          skills: skills.control.value.split(",").map((value) => value.trim()).filter(Boolean),
          experience_years: Number(years.control.value || 0),
          job_title: jobTitle.control.value.trim(),
          summary: summary.control.value.trim(),
          degree: degree.control.value.trim(),
          field: fieldOfStudy.control.value.trim(),
          projects: projects.control.value.split(/\r?\n/).map((value) => value.trim()).filter(Boolean),
        },
      });
      showMessage(manualMessage, t("uploadQueued"), "success");
    } catch (error) {
      showMessage(manualMessage, errorText(error), "error");
    } finally {
      manualSubmit.disabled = false;
    }
  });

  return element("section", { className: "panel stack" }, [
    element("h2", { textContent: t("cvSection") }),
    element("p", { className: "muted", textContent: t("cvDisclosure") }),
    uploadForm,
    element("details", {}, [
      element("summary", { textContent: t("manualEntry") }),
      manualForm,
    ]),
  ]);
}

function createSchedulingPanel(application, navigate) {
  const message = element("div", { "aria-live": "polite" });
  const slots = element("div", { className: "stack" });
  const language = element("select", { id: "slot-language", name: "preferred_lang" }, [
    element("option", { value: "mixed", textContent: t("languageMixed") }),
    element("option", { value: "ar", textContent: t("languageArabic") }),
    element("option", { value: "en", textContent: t("languageEnglish") }),
  ]);
  const mode = element("select", { id: "slot-mode", name: "mode" }, [
    element("option", { value: "mixed", textContent: t("voiceAndText") }),
    element("option", { value: "text", textContent: t("textOnly") }),
  ]);
  const loadButton = button("loadSlots", "button button-secondary");
  const bookButton = button("bookSlot", "button", "submit");
  const select = element("select", { id: "slot-select", name: "slot_id", required: true });
  const bookingForm = element("form", { className: "form" }, [
    element("div", { className: "form-row" }, [
      element("div", { className: "field" }, [element("label", { for: language.id, textContent: t("preferredLanguage") }), language]),
      element("div", { className: "field" }, [element("label", { for: mode.id, textContent: t("interviewMode") }), mode]),
    ]),
    element("div", { className: "field" }, [
      element("label", { for: select.id, textContent: t("scheduleTitle") }),
      select,
    ]),
    bookButton,
    message,
  ]);
  bookingForm.hidden = true;

  async function refreshSlots(preserveMessage = false) {
    if (!preserveMessage) message.replaceChildren();
    slots.replaceChildren(element("p", { className: "muted", textContent: t("loading") }));
    try {
      const result = await api(`/v1/slots?job_id=${encodeURIComponent(application.job_id)}`);
      slots.replaceChildren();
      select.replaceChildren();
      if (!Array.isArray(result) || result.length === 0) {
        slots.append(element("p", { className: "notice", textContent: t("noSlots") }));
        bookingForm.hidden = true;
        return;
      }
      for (const slot of result) {
        const label = `${formatDate(slot.start_at)} – ${formatDate(slot.end_at)}`;
        select.append(element("option", { value: slot.id, textContent: label }));
      }
      bookingForm.hidden = false;
      slots.append(bookingForm);
    } catch (error) {
      showMessage(slots, errorText(error), "error");
    }
  }

  loadButton.addEventListener("click", refreshSlots);
  bookingForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    message.replaceChildren();
    bookButton.disabled = true;
    try {
      if (!await prepareMutation(message)) return;
      const booked = await api(`/v1/slots/${encodeURIComponent(select.value)}/book`, {
        method: "POST",
        body: {
          application_id: application.id,
          preferred_lang: language.value,
          mode: mode.value,
        },
      });
      showMessage(message, t("interviewBooked"), "success");
      const open = element("button", { className: "button", type: "button", textContent: t("openInterview") });
      open.addEventListener("click", () => navigate(`#/interview/${encodeURIComponent(booked.interview_id)}`));
      message.append(open);
    } catch (error) {
      if (error?.status === 409 && error.code === "slot_unavailable") {
        showMessage(message, t("slotConflict"), "warning");
        await refreshSlots(true);
      } else {
        showMessage(message, error?.status === 409 ? bookingErrorText(error) : errorText(error), "error");
      }
    } finally {
      bookButton.disabled = false;
    }
  });

  return element("section", { className: "panel stack" }, [
    element("h2", { textContent: t("scheduleTitle") }),
    element("p", { className: "muted", textContent: t("scheduleIntro") }),
    loadButton,
    slots,
  ]);
}
