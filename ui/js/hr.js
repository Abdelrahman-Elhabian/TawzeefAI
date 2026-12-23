import { api } from "./api.js";
import { createModal, element, showMessage, toast } from "./dom.js";
import { formatDate, t } from "./i18n.js";

function errorText(error) {
  if (error?.status === 401) return t("errorUnauthorized");
  if (error?.status === 403) return t("errorForbidden");
  if (error?.status === 404) return t("errorNotFound");
  if (error?.status === 409) return t("errorConflict");
  if (error?.status === 429) return t("rateLimited", { seconds: error.retryAfter || "60" });
  return t("errorGeneric");
}

function heading(kicker, title, intro) {
  return element("header", { className: "section-heading" }, [
    element("div", {}, [
      element("p", { className: "eyebrow", textContent: kicker }),
      element("h1", { textContent: title }),
      intro ? element("p", { className: "muted", textContent: intro }) : null,
    ]),
  ]);
}

function textField(labelText, control, hint) {
  return element("label", { className: "field" }, [
    element("span", { className: "field-label", textContent: labelText }),
    control,
    hint ? element("span", { className: "help-text", textContent: hint }) : null,
  ]);
}

function pretty(value) {
  return JSON.stringify(value ?? {}, null, 2);
}

function metricCard(label, value) {
  return element("article", { className: "metric-card" }, [
    element("p", { className: "muted", textContent: label }),
    element("strong", { textContent: value == null ? "—" : String(value) }),
  ]);
}

function detailList(entries) {
  return element("dl", { className: "detail-list" }, entries.flatMap(([label, value]) => [
    element("dt", { textContent: label }),
    element("dd", { dir: "auto", textContent: value == null || value === "" ? "—" : String(value) }),
  ]));
}

export async function renderHR(container) {
  const root = element("section", { className: "workspace stack" });
  root.append(heading(t("hrWorkspace"), t("hrTitle"), t("hrIntro")));
  const feedback = element("div", { "aria-live": "polite", "aria-atomic": "true" });
  const metrics = element("div", { className: "metric-grid" });
  const notifications = element("section", { className: "panel stack" });
  const rankingArea = element("section", { className: "stack" });
  root.append(metrics, notifications, rankingArea, feedback);
  container.replaceChildren(root);

  let dashboard;
  try {
    dashboard = await api("/v1/hr/dashboard");
  } catch (error) {
    showMessage(feedback, errorText(error), "error");
    return;
  }

  const funnelCount = Object.values(dashboard.application_funnel || {}).reduce((sum, count) => sum + Number(count || 0), 0);
  const interviewCount = Object.values(dashboard.interview_counts || {}).reduce((sum, count) => sum + Number(count || 0), 0);
  metrics.replaceChildren(
    metricCard(t("hrAssignedJobs"), (dashboard.assigned_jobs || []).length),
    metricCard(t("hrApplications"), funnelCount),
    metricCard(t("hrInterviews"), interviewCount),
    metricCard(t("hrPendingInquiries"), dashboard.pending_inquiries),
    metricCard(t("hrAvgCvScore"), dashboard.avg_cv_score),
    metricCard(t("hrUnreadNotifications"), dashboard.unread_notifications),
  );

  notifications.append(
    element("h2", { textContent: t("hrNotifications") }),
    element("p", { className: "help-text", textContent: t("hrNotificationsPrivacy") }),
  );
  try {
    const items = await api("/v1/hr/notifications");
    if (!items.length) notifications.append(element("p", { className: "muted", textContent: t("hrNoNotifications") }));
    for (const item of items) {
      notifications.append(element("article", { className: "notification-item" }, [
        element("h3", { dir: "auto", textContent: item.title }),
        element("p", { dir: "auto", textContent: item.body }),
        element("time", { className: "help-text", textContent: formatDate(item.created_at) }),
      ]));
    }
  } catch (error) {
    notifications.append(element("p", { className: "banner banner-error", role: "alert", textContent: errorText(error) }));
  }

  rankingArea.append(element("h2", { textContent: t("hrRanking") }));
  const jobs = dashboard.assigned_jobs || [];
  if (!jobs.length) {
    rankingArea.append(element("p", { className: "notice notice-info", textContent: t("hrNoAssignedJobs") }));
    return;
  }
  const jobPicker = element("select", { id: "hr-job-picker", "aria-label": t("hrAssignedJobs") },
    jobs.map((jobId) => element("option", { value: jobId, textContent: jobId })));
  const rankingContent = element("div", { className: "stack" }, [
    element("div", { className: "stack", id: "hr-application-detail" }),
    element("div", { className: "grid", id: "hr-ranking-list" }),
    element("button", {
      className: "button button-secondary",
      id: "hr-ranking-next",
      type: "button",
      textContent: t("hrLoadMore"),
      hidden: true,
    }),
  ]);
  const detailRegion = rankingContent.children[0];
  const listRegion = rankingContent.children[1];
  const nextPage = rankingContent.children[2];
  let nextCursor = null;
  rankingArea.append(textField(t("hrChooseJob"), jobPicker), rankingContent);

  async function loadRanking(cursor = null) {
    if (!cursor) {
      nextCursor = null;
      listRegion.replaceChildren(element("p", { className: "muted", textContent: t("loading") }));
      nextPage.hidden = true;
    } else nextPage.disabled = true;
    try {
      const params = new URLSearchParams({ limit: "50" });
      if (cursor) params.set("cursor", cursor);
      const result = await api(`/v1/hr/jobs/${encodeURIComponent(jobPicker.value)}/ranking?${params.toString()}`);
      if (!result.items?.length) {
        if (!cursor) listRegion.replaceChildren(element("p", { className: "muted", textContent: t("hrNoRankedApplications") }));
        nextPage.hidden = true;
        return;
      }
      const cards = result.items.map((item) => {
        const profile = item.masked_profile || {};
        const profileRows = Object.entries(profile).map(([key, value]) => {
          const rendered = typeof value === "string" ? value : pretty(value);
          return element("div", { className: "masked-field" }, [
            element("strong", { textContent: key }),
            element("span", { dir: "auto", textContent: rendered }),
          ]);
        });
        const open = element("button", {
          className: "button button-secondary button-small",
          type: "button",
          textContent: t("hrReviewApplication"),
        });
        open.addEventListener("click", () => void loadApplication(item.application_id));
        return element("article", { className: "card hr-candidate-card" }, [
          element("div", { className: "card-heading" }, [
            element("h3", { textContent: profile.pseudonym || t("hrCandidate") }),
            element("span", { className: "status-pill", textContent: t(`applicationStatus${capitalize(item.status)}`) || item.status }),
          ]),
          detailList([
            [t("status"), item.status],
            [t("hrCreatedAt"), formatDate(item.created_at)],
            [t("hrParseStatus"), item.parse_status],
            [t("hrCvScore"), item.cv_score?.total],
            [t("hrCvRoute"), item.cv_score?.route],
            [t("hrInterviewScore"), item.interview_score?.total_score],
          ]),
          profileRows.length
            ? element("details", {}, [
              element("summary", { textContent: t("hrMaskedProfile") }),
              element("div", { className: "masked-profile" }, profileRows),
            ])
            : element("p", { className: "muted", textContent: t("hrNoProfileData") }),
          item.cv_flags?.length
            ? element("p", { className: "notice notice-warning", dir: "auto", textContent: item.cv_flags.join(", ") })
            : null,
          open,
        ]);
      });
      if (cursor) listRegion.append(...cards);
      else listRegion.replaceChildren(...cards);
      nextCursor = result.next_cursor;
      nextPage.hidden = !result.has_more || !nextCursor;
    } catch (error) {
      showMessage(listRegion, errorText(error), "error");
      nextPage.hidden = true;
    } finally {
      nextPage.disabled = false;
    }
  }

  async function loadApplication(applicationId) {
    detailRegion.replaceChildren(element("p", { className: "muted", textContent: t("loading") }));
    try {
      const application = await api(`/v1/hr/applications/${encodeURIComponent(applicationId)}`);
      renderApplicationReview(detailRegion, application, loadApplication, loadRanking, () => detailRegion.replaceChildren());
    } catch (error) {
      showMessage(detailRegion, errorText(error), "error");
    }
  }

  jobPicker.addEventListener("change", () => void loadRanking());
  nextPage.addEventListener("click", () => {
    if (nextCursor) void loadRanking(nextCursor);
  });
  await loadRanking();
}

function capitalize(value) {
  return String(value || "").replace(/(^|_)([a-z])/g, (_, separator, character) => character.toUpperCase());
}

function renderApplicationReview(container, application, refreshDetail, refreshRanking, onClose) {
  const report = application.interview?.report;
  const cv = application.cv_score;
  const close = element("button", {
    className: "button button-quiet button-small",
    type: "button",
    textContent: t("close"),
  });
  close.addEventListener("click", onClose);
  const review = element("article", { className: "panel stack" }, [
    element("div", { className: "card-heading" }, [
      element("h2", { textContent: t("hrApplicationReview") }),
      close,
    ]),
    element("p", { className: "notice notice-info", textContent: t("hrMaskedReviewNotice") }),
    detailList([
      [t("status"), application.status],
      [t("hrApplicationVersion"), application.version],
      [t("hrJobVersion"), application.job_version],
      [t("hrInterviewStatus"), application.interview?.status],
      [t("hrReportStatus"), report?.status],
    ]),
  ]);

  if (application.masked_profile) {
    review.append(element("section", { className: "stack" }, [
      element("h3", { textContent: t("hrMaskedProfile") }),
      element("pre", { className: "safe-data", dir: "auto", textContent: pretty(application.masked_profile) }),
    ]));
  }
  if (cv) {
    review.append(element("section", { className: "stack" }, [
      element("h3", { textContent: t("hrCvScore") }),
      detailList([
        [t("hrTotalScore"), cv.total],
        [t("hrCvRoute"), cv.route],
        [t("hrConfigVersion"), cv.config_version],
        [t("hrRubricHash"), cv.rubric_hash],
      ]),
      element("details", {}, [
        element("summary", { textContent: t("hrScoreEvidence") }),
        element("pre", { className: "safe-data", dir: "auto", textContent: pretty({ breakdown: cv.breakdown, evidence: cv.evidence, flags: cv.flags }) }),
      ]),
    ]));
  }
  if (report) {
    review.append(element("section", { className: "stack" }, [
      element("h3", { textContent: t("hrInterviewScore") }),
      detailList([
        [t("hrTotalScore"), report.total_score],
        [t("hrCoverageComplete"), report.coverage_complete ? t("yes") : t("no")],
        [t("hrReportVersion"), report.report_version],
        [t("hrSummary"), report.summary_text],
      ]),
    ]));
    for (const skill of report.skill_scores || []) {
      review.append(element("article", { className: "panel stack" }, [
        element("h4", { dir: "auto", textContent: skill.skill_key }),
        detailList([[t("hrSkillScore"), skill.score], [t("hrWeight"), skill.weight]]),
        element("details", {}, [
          element("summary", { textContent: t("hrEvidenceSpans") }),
          element("pre", { className: "safe-data", dir: "auto", textContent: pretty((report.evidence_spans || []).filter((item) => item.skill_key === skill.skill_key)) }),
        ]),
        overrideForm(report, skill),
      ]));
    }
    if (report.practical_recommendations?.length) {
      review.append(element("section", { className: "stack" }, [
        element("h3", { textContent: t("hrRecommendations") }),
        element("ul", {}, report.practical_recommendations.map((item) =>
          element("li", { dir: "auto", textContent: typeof item === "string" ? item : pretty(item) }))),
      ]));
    }
  }

  if (application.inquiries?.length) {
    review.append(element("section", { className: "stack" }, [
      element("h3", { textContent: t("hrCandidateInquiries") }),
      ...application.inquiries.map((inquiry) => inquiryCard(inquiry, application.application_id, refreshDetail)),
    ]));
  }

  review.append(decisionForm(application, refreshDetail, refreshRanking));
  review.append(piiRevealButton(application.application_id));
  container.replaceChildren(review);
}

function overrideForm(report, skill) {
  const score = element("input", { type: "number", min: "0", max: "100", step: "0.1", required: true, value: String(skill.score ?? 0) });
  const reason = element("textarea", { required: true, minLength: 5, maxLength: 1000, dir: "auto" });
  const submit = element("button", { className: "button button-quiet button-small", type: "submit", textContent: t("hrOverrideScore") });
  const feedback = element("div", { "aria-live": "polite", "aria-atomic": "true" });
  const form = element("form", { className: "form compact-form" }, [
    textField(t("hrOverrideScore"), score),
    textField(t("hrReason"), reason),
    submit,
    feedback,
  ]);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!form.reportValidity()) return;
    submit.disabled = true;
    try {
      await api(`/v1/hr/reports/${encodeURIComponent(report.report_id)}/overrides`, {
        method: "POST",
        body: { skill_key: skill.skill_key, override_score: Number(score.value), reason: reason.value.trim() },
      });
      toast(t("hrOverrideSaved"), "success");
      form.reset();
    } catch (error) {
      showMessage(feedback, errorText(error), "error");
    } finally {
      submit.disabled = false;
    }
  });
  return form;
}

function inquiryCard(inquiry, applicationId, refreshDetail) {
  const form = element("form", { className: "form compact-form" });
  const reply = element("textarea", { required: true, minLength: 2, maxLength: 2000, dir: "auto" });
  const submit = element("button", { className: "button button-secondary button-small", type: "submit", textContent: t("hrReplyInquiry") });
  const feedback = element("div", { "aria-live": "polite", "aria-atomic": "true" });
  form.append(textField(t("hrReplyText"), reply), submit, feedback);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!form.reportValidity()) return;
    submit.disabled = true;
    try {
      await api(`/v1/hr/inquiries/${encodeURIComponent(inquiry.inquiry_id)}/reply`, {
        method: "POST",
        body: { reply_text: reply.value.trim() },
      });
      toast(t("hrReplySaved"), "success");
      await refreshDetail(applicationId);
    } catch (error) {
      showMessage(feedback, errorText(error), "error");
    } finally {
      submit.disabled = false;
    }
  });
  return element("article", { className: "panel stack" }, [
    element("p", { className: "eyebrow", textContent: inquiry.answer_status }),
    element("p", { dir: "auto", textContent: inquiry.question_text }),
    inquiry.answer_text ? element("p", { dir: "auto", textContent: inquiry.answer_text }) : null,
    inquiry.sources?.length ? element("pre", { className: "safe-data", dir: "auto", textContent: pretty(inquiry.sources) }) : null,
    inquiry.hr_reply_text ? element("p", { className: "notice notice-info", dir: "auto", textContent: inquiry.hr_reply_text }) : null,
    form,
  ]);
}

function decisionForm(application, refreshDetail, refreshRanking) {
  const action = element("select", {}, ["clarify", "hold", "accept", "reject"].map((value) =>
    element("option", { value, textContent: t(`hrDecision${capitalize(value)}`) })));
  const reason = element("textarea", { required: true, minLength: 5, maxLength: 2000, dir: "auto" });
  const submit = element("button", { className: "button", type: "submit", textContent: t("hrSaveDecision") });
  const feedback = element("div", { "aria-live": "polite", "aria-atomic": "true" });
  const form = element("form", { className: "form stack decision-form" }, [
    element("h3", { textContent: t("hrHumanDecision") }),
    element("p", { className: "notice notice-warning", textContent: t("hrDecisionDisclosure") }),
    textField(t("hrDecisionAction"), action),
    textField(t("hrReason"), reason),
    submit,
    feedback,
  ]);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!form.reportValidity()) return;
    submit.disabled = true;
    try {
      await api(`/v1/hr/applications/${encodeURIComponent(application.application_id)}/decision`, {
        method: "POST",
        body: {
          action: action.value,
          reason: reason.value.trim(),
          expected_application_version: application.version,
          expected_report_version: application.interview?.report?.report_version ?? null,
        },
      });
      toast(t("hrDecisionSaved"), "success");
      await refreshDetail(application.application_id);
      await refreshRanking();
    } catch (error) {
      if (error?.status === 409) {
        await refreshDetail(application.application_id);
        toast(t("hrDecisionConflictRefresh"), "warning");
      } else {
        showMessage(feedback, errorText(error), "error");
      }
    } finally {
      submit.disabled = false;
    }
  });
  return form;
}

function piiRevealButton(applicationId) {
  const button = element("button", {
    className: "button button-danger button-small",
    type: "button",
    textContent: t("hrRevealIdentity"),
  });
  button.addEventListener("click", () => {
    const purpose = element("textarea", { required: true, minLength: 5, maxLength: 500, dir: "auto" });
    const result = element("div", { className: "stack", "aria-live": "polite" });
    const feedback = element("div", { "aria-live": "polite", "aria-atomic": "true" });
    const submit = element("button", { className: "button button-danger", type: "submit", textContent: t("hrRevealIdentity") });
    const form = element("form", { className: "form" }, [
      element("p", { className: "notice notice-warning", textContent: t("hrPiiDisclosure") }),
      textField(t("hrPiiPurpose"), purpose),
      submit,
      feedback,
      result,
    ]);
    let revealed = null;
    createModal({
      title: t("hrRevealIdentity"),
      body: form,
      closeLabel: t("close"),
      onClose: () => { revealed = null; },
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (!form.reportValidity()) return;
      submit.disabled = true;
      try {
        revealed = await api(`/v1/hr/applications/${encodeURIComponent(applicationId)}/pii-reveal`, {
          method: "POST",
          body: { purpose: purpose.value.trim() },
        });
        result.replaceChildren(element("pre", {
          className: "safe-data",
          dir: "auto",
          textContent: pretty({
            account_identity: revealed.account_identity,
            cv_identity: revealed.cv_identity,
            purpose_logged: revealed.purpose_logged,
          }),
        }));
        submit.remove();
      } catch (error) {
        showMessage(feedback, errorText(error), "error");
      } finally {
        submit.disabled = false;
      }
    });
  });
  return button;
}
