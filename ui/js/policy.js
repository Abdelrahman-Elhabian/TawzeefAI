import { api } from "./api.js";
import { element, showMessage } from "./dom.js";
import { t } from "./i18n.js";

function errorText(error) {
  if (error?.status === 401) return t("errorUnauthorized");
  if (error?.status === 403) return t("errorForbidden");
  if (error?.status === 429) return t("rateLimited", { seconds: error.retryAfter || "60" });
  return t("errorGeneric");
}

function sourceList(sources) {
  if (!sources.length) return element("p", { className: "muted", textContent: t("policyNoSources") });
  return element("ul", {}, sources.map((source) => {
    const parts = [source.doc, source.section, source.version, source.page ? `${t("page")} ${source.page}` : ""]
      .filter(Boolean);
    return element("li", { dir: "auto", textContent: parts.join(" · ") });
  }));
}

export function renderPolicy(container) {
  const question = element("textarea", {
    id: "policy-question",
    name: "question",
    required: true,
    minLength: 2,
    maxLength: 1000,
    dir: "auto",
    placeholder: t("policyQuestionPlaceholder"),
    "aria-describedby": "policy-hint",
  });
  const output = element("section", {
    className: "panel stack",
    "aria-live": "polite",
    "aria-atomic": "true",
  });
  const submit = element("button", {
    className: "button",
    type: "submit",
    textContent: t("policyAsk"),
  });
  const form = element("form", { className: "form policy-form" }, [
    element("label", { className: "field", for: "policy-question" }, [
      element("span", { className: "field-label", textContent: t("policyQuestion") }),
      question,
      element("span", { id: "policy-hint", className: "help-text", textContent: t("policyScopeHint") }),
    ]),
    submit,
  ]);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!form.reportValidity()) return;
    submit.disabled = true;
    output.replaceChildren(element("p", { className: "muted", textContent: t("loading") }));
    try {
      const reply = await api("/v1/rag/policy", {
        method: "POST",
        body: { question: question.value.trim() },
      });
      const answer = element("article", { className: "rag-answer stack" }, [
        element("p", { className: "eyebrow", textContent: reply.found ? t("policySupported") : t("policyNotFound") }),
        element("p", { dir: "auto", textContent: reply.answer || t("policyNotFound") }),
      ]);
      const sourcePanel = element("div", { className: "stack" }, [
        element("h3", { textContent: t("policySources") }),
        sourceList(reply.sources || []),
      ]);
      output.replaceChildren(answer, sourcePanel);
      if (!reply.found) {
        output.prepend(element("div", {
          className: "notice notice-warning",
          textContent: t("policyAbstention"),
        }));
      }
    } catch (error) {
      showMessage(output, errorText(error), "error");
    } finally {
      submit.disabled = false;
    }
  });

  container.replaceChildren(
    element("section", { className: "workspace stack" }, [
      element("header", { className: "section-heading" }, [
        element("div", {}, [
          element("p", { className: "eyebrow", textContent: t("employeeWorkspace") }),
          element("h1", { textContent: t("policyTitle") }),
        ]),
      ]),
      element("p", { className: "muted", textContent: t("policyIntro") }),
      element("div", { className: "notice notice-info", textContent: t("policyPrivacy") }),
      form,
      output,
    ]),
  );
}
