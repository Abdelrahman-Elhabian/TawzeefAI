import {
  getUser,
  landingHash,
  renderAuthView,
  restoreSession,
  signOut,
} from "./auth.js";
import { renderAdmin } from "./admin.js";
import { renderAuditor } from "./auditor.js";
import { renderBank } from "./bank.js";
import { renderApplications, renderJobs } from "./candidate.js";
import { element, showMessage, toast } from "./dom.js";
import { renderHR } from "./hr.js";
import { setLocale, t, toggleLocale } from "./i18n.js";
import { renderInterview } from "./interview_voice.js";
import { renderPolicy } from "./policy.js";

const view = document.getElementById("app-view");
const nav = document.getElementById("primary-nav");
const actions = document.getElementById("auth-actions");
const userIndicator = document.getElementById("user-indicator");
const pageStatus = document.getElementById("page-status");
function parseRoute() {
  const raw = window.location.hash.replace(/^#\/?/, "");
  const parts = raw.split("/").filter(Boolean);
  let decoded = [];
  try {
    decoded = parts.map((part) => decodeURIComponent(part));
  } catch {
    return { name: "not-found" };
  }
  if (!decoded.length) return { name: "home" };
  if (decoded[0] === "jobs") return { name: "jobs", jobId: decoded[1] };
  if (decoded[0] === "applications") return { name: "applications", applicationId: decoded[1] };
  if (decoded[0] === "interview" && decoded[1]) return { name: "interview", interviewId: decoded[1] };
  if (decoded[0] === "login") return { name: "login" };
  if (decoded[0] === "register") return { name: "register" };
  const legacyFeature = decoded[0] === "batch2b" ? decoded[1] : decoded[0];
  if (legacyFeature === "employee" || legacyFeature === "policy") return { name: "policy" };
  if (["hr", "bank", "admin", "auditor"].includes(legacyFeature)) return { name: legacyFeature };
  return { name: "not-found" };
}

function navigate(hash) {
  if (window.location.hash === hash) {
    void renderRoute();
  } else {
    window.location.hash = hash;
  }
}

function clearStatus() {
  pageStatus.replaceChildren();
}

function statusMessage(message, kind = "info") {
  showMessage(pageStatus, message, kind);
}

function anchor(label, hash, current) {
  const link = element("a", {
    className: "nav-link",
    href: hash,
    textContent: label,
  });
  if (current) link.setAttribute("aria-current", "page");
  return link;
}

function updateNavigation(route) {
  const user = getUser();
  const links = [];
  if (user?.role === "candidate") {
    links.push(anchor(t("navJobs"), "#/jobs", route.name === "jobs"));
    links.push(anchor(t("navApplications"), "#/applications", route.name === "applications"));
  } else if (user?.role === "employee") {
    links.push(anchor(t("navEmployee"), "#/policy", route.name === "policy"));
  } else if (user?.role === "hr") {
    links.push(anchor(t("navEmployee"), "#/policy", route.name === "policy"));
    links.push(anchor(t("navHr"), "#/hr", route.name === "hr"));
    links.push(anchor(t("navBank"), "#/bank", route.name === "bank"));
  } else if (user?.role === "admin") {
    links.push(anchor(t("navAdmin"), "#/admin", route.name === "admin"));
  } else if (user?.role === "auditor") {
    links.push(anchor(t("navAuditor"), "#/auditor", route.name === "auditor"));
  } else {
    links.push(anchor(t("navJobs"), "#/jobs", route.name === "jobs"));
  }
  nav.setAttribute("aria-label", t("primaryNavigation"));
  nav.replaceChildren(...links);

  if (user) {
    userIndicator.textContent = `${t("welcome")}, ${user.full_name || user.email || ""}`;
    const logout = element("button", {
      className: "button button-quiet button-small",
      type: "button",
      textContent: t("logout"),
    });
    logout.addEventListener("click", async () => {
      logout.disabled = true;
      try {
        const signedOut = await signOut();
        if (!signedOut) {
          statusMessage(t("errorUnauthorized"), "warning");
          return;
        }
        toast(t("logout"), "success");
        navigate("#/login");
      } catch {
        statusMessage(t("errorGeneric"), "error");
      } finally {
        logout.disabled = false;
      }
    });
    actions.replaceChildren(logout);
  } else {
    userIndicator.textContent = "";
    actions.replaceChildren(
      element("a", { className: "button button-quiet button-small", href: "#/login", textContent: t("login") }),
    );
  }
}

function homeView() {
  const user = getUser();
  const content = element("section", { className: "hero" }, [
    element("div", {}, [
      element("p", { className: "eyebrow", textContent: "TawzeefAI" }),
      element("h1", { textContent: t("homeTitle") }),
      element("p", { className: "hero-copy", textContent: t("homeCopy") }),
      element("div", { className: "card-actions" }, [
        element("a", { className: "button", href: user ? "#/jobs" : "#/register", textContent: t("homeBrowse") }),
        user?.role === "candidate"
          ? element("a", { className: "button button-secondary", href: "#/applications", textContent: t("homeApplications") })
          : null,
      ]),
    ]),
    element("aside", { className: "hero-panel stack" }, [
      element("h2", { textContent: t("homePanelTitle") }),
      element("p", { className: "muted", textContent: t("homePanelCopy") }),
      element("div", { className: "notice notice-info", textContent: t("humanReview") }),
    ]),
  ]);
  view.replaceChildren(content);
}

function accessDeniedView() {
  view.replaceChildren(element("section", { className: "card stack" }, [
    element("h1", { textContent: t("accessDeniedTitle") }),
    element("p", { className: "muted", textContent: t("accessDeniedCopy") }),
    element("a", { className: "button button-secondary", href: "#/", textContent: t("back") }),
  ]));
}

function errorText(error) {
  if (error instanceof TypeError || error.name === "TypeError") return t("errorNetwork");
  if (error.status === 401) return t("errorUnauthorized");
  return t("errorGeneric");
}

async function renderRoute() {
  const route = parseRoute();
  updateNavigation(route);
  clearStatus();

  const user = getUser();
  if (route.name === "home") {
    homeView();
    return;
  }
  if (route.name === "login" || route.name === "register") {
    renderAuthView(view, { mode: route.name, navigate });
    return;
  }
  if (route.name === "jobs" && !user) {
    await renderJobs(view, route, { navigate });
    return;
  }
  if (!user) {
    navigate("#/login");
    renderAuthView(view, { mode: "login", navigate });
    return;
  }
  if (route.name === "policy" && ["employee", "hr"].includes(user.role)) {
    renderPolicy(view);
  } else if (route.name === "hr" && user.role === "hr") {
    await renderHR(view);
  } else if (route.name === "bank" && user.role === "hr") {
    await renderBank(view);
  } else if (route.name === "admin" && user.role === "admin") {
    await renderAdmin(view);
  } else if (route.name === "auditor" && user.role === "auditor") {
    await renderAuditor(view);
  } else if (user.role === "candidate" && route.name === "jobs") {
    await renderJobs(view, route, { navigate });
  } else if (user.role === "candidate" && route.name === "applications") {
    await renderApplications(view, route, { navigate });
  } else if (user.role === "candidate" && route.name === "interview") {
    await renderInterview(view, route.interviewId);
  } else {
    accessDeniedView();
  }
}

document.getElementById("language-toggle").addEventListener("click", () => {
  toggleLocale();
});
document.getElementById("theme-toggle").addEventListener("click", (event) => {
  const root = document.documentElement;
  const isDark = root.dataset.theme !== "dark";
  root.dataset.theme = isDark ? "dark" : "light";
  event.currentTarget.setAttribute("aria-pressed", String(isDark));
  event.currentTarget.setAttribute("aria-label", t("themeSwitch"));
  event.currentTarget.textContent = t(isDark ? "themeDark" : "themeLight");
});
window.addEventListener("hashchange", () => void renderRoute());
document.addEventListener("tawzeef:localechange", () => {
  const languageButton = document.getElementById("language-toggle");
  languageButton.setAttribute("aria-label", t("languageSwitch"));
  languageButton.textContent = document.documentElement.lang === "ar" ? "English" : "العربية";
  document.getElementById("theme-toggle").setAttribute("aria-label", t("themeSwitch"));
  void renderRoute();
});

setLocale("en");
document.getElementById("language-toggle").textContent = "العربية";
document.getElementById("language-toggle").setAttribute("aria-label", t("languageSwitch"));
const prefersDark = window.matchMedia?.("(prefers-color-scheme: dark)").matches || false;
document.documentElement.dataset.theme = prefersDark ? "dark" : "light";
document.getElementById("theme-toggle").setAttribute("aria-pressed", String(prefersDark));
document.getElementById("theme-toggle").setAttribute("aria-label", t("themeSwitch"));
document.getElementById("theme-toggle").textContent = t(prefersDark ? "themeDark" : "themeLight");

try {
  await restoreSession();
} catch (error) {
  statusMessage(errorText(error), "warning");
}

if (!window.location.hash) {
  window.location.hash = getUser() ? landingHash() : "#/";
} else {
  await renderRoute();
}
