import { api, hasCsrfToken, setCsrfToken } from "./api.js";
import { createModal, element, showMessage } from "./dom.js";
import { t } from "./i18n.js";

let currentUser = null;
let restoredSession = false;
let reauthRequest = null;

export function getUser() {
  return currentUser;
}

export function isCandidate() {
  return currentUser?.role === "candidate";
}

export function landingHash(user = currentUser) {
  if (!user) return "#/login";
  if (user.role === "candidate") return "#/jobs";
  if (user.role === "employee") return "#/employee";
  if (user.role === "hr") return "#/hr";
  if (user.role === "admin") return "#/admin";
  if (user.role === "auditor") return "#/auditor";
  return "#/";
}

export async function restoreSession() {
  try {
    currentUser = await api("/v1/auth/me");
    restoredSession = true;
    return currentUser;
  } catch (error) {
    if (error.status === 401 || error.status === 403 || error.status === 404) {
      currentUser = null;
      restoredSession = false;
      setCsrfToken("");
      return null;
    }
    throw error;
  }
}

export function sessionNeedsReauthentication() {
  return Boolean(currentUser && restoredSession && !hasCsrfToken());
}

function updateFromAuthResponse(data) {
  currentUser = data.user;
  restoredSession = false;
  setCsrfToken(data.csrf_token);
  return currentUser;
}

export async function signIn(credentials) {
  const data = await api("/v1/auth/login", { method: "POST", body: credentials });
  return updateFromAuthResponse(data);
}

export async function registerCandidate(details) {
  const data = await api("/v1/auth/register", { method: "POST", body: details });
  return updateFromAuthResponse(data);
}

export async function signOut() {
  if (!hasCsrfToken()) {
    const restored = await requestCsrfToken();
    if (!restored) return false;
  }
  await api("/v1/auth/logout", { method: "POST" });
  currentUser = null;
  restoredSession = false;
  setCsrfToken("");
  return true;
}

export function ensureCsrfToken() {
  return hasCsrfToken() ? Promise.resolve(true) : requestCsrfToken();
}

function field(labelKey, name, type, options = {}) {
  const input = element("input", {
    id: `reauth-${name}`,
    name,
    type,
    autocomplete: options.autocomplete,
    required: Boolean(options.required),
    inputmode: options.inputmode,
    maxlength: options.maxlength,
  });
  return {
    control: input,
    wrapper: element("div", { className: "field" }, [
      element("label", { for: input.id, textContent: t(labelKey) }),
      input,
    ]),
  };
}

function requestCsrfToken() {
  if (reauthRequest) return reauthRequest;
  if (!currentUser) return Promise.resolve(false);

  reauthRequest = new Promise((resolve) => {
    let settled = false;
    const finish = (result) => {
      if (settled) return;
      settled = true;
      reauthRequest = null;
      resolve(result);
    };

    const errors = element("div", { "aria-live": "polite" });
    const email = field("email", "email", "email", { autocomplete: "username", required: true });
    email.control.value = currentUser.email || "";
    const password = field("password", "password", "password", {
      autocomplete: "current-password",
      required: true,
    });
    const totp = field("mfaCode", "totp_code", "text", {
      autocomplete: "one-time-code",
      inputmode: "numeric",
      maxlength: "32",
    });
    const recovery = field("recoveryCode", "recovery_code", "text", { maxlength: "64" });
    const form = element("form", { className: "form", novalidate: true }, [
      element("p", { className: "muted", textContent: t("reauthCopy") }),
      errors,
      email.wrapper,
      password.wrapper,
      element("details", {}, [
        element("summary", { textContent: `${t("mfaCode")} / ${t("recoveryCode")}` }),
        element("div", { className: "stack" }, [totp.wrapper, recovery.wrapper]),
      ]),
      element("button", { className: "button", type: "submit", textContent: t("login") }),
    ]);

    const modal = createModal({
      title: t("reauthTitle"),
      body: form,
      closeLabel: t("close"),
      onClose: () => finish(false),
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      errors.replaceChildren();
      const body = {
        email: email.control.value.trim(),
        password: password.control.value,
      };
      if (totp.control.value.trim()) body.totp_code = totp.control.value.trim();
      if (recovery.control.value.trim()) body.recovery_code = recovery.control.value.trim();
      try {
        await signIn(body);
        finish(true);
        modal.close();
      } catch (error) {
        if (error.code === "invalid_mfa_code") {
          form.querySelector("details")?.setAttribute("open", "");
          totp.control.focus();
        }
        showMessage(errors, authErrorText(error), "error");
      }
    });
  });
  return reauthRequest;
}

function authErrorText(error) {
  if (error.code === "mfa_enrollment_required") return t("errorMfaEnrollment");
  if (error.code === "invalid_mfa_code") return t("errorMfa");
  if (error.code === "invalid_credentials") return t("errorUnauthorized");
  if (error.status === 429) {
    const seconds = Number(error.retryAfter || error.detail?.retry_after || 0);
    return t("rateLimited", { seconds: Math.max(1, seconds) });
  }
  if (error.status === 403) return t("errorOrigin");
  if (error.status === 422) return t("errorInvalidRequest");
  return t("errorGeneric");
}

export function renderAuthView(root, { mode, navigate }) {
  const isRegister = mode === "register";
  const errors = element("div", { "aria-live": "polite" });
  const form = element("form", { className: "form" });
  const fullName = isRegister
    ? field("fullName", "full_name", "text", { autocomplete: "name", required: true, maxlength: "120" })
    : null;
  const email = field("email", "email", "email", { autocomplete: "username", required: true });
  const password = field("password", "password", "password", {
    autocomplete: isRegister ? "new-password" : "current-password",
    required: true,
    maxlength: "128",
  });
  if (isRegister) password.control.minLength = 10;

  form.append(
    errors,
    ...(fullName ? [fullName.wrapper] : []),
    email.wrapper,
    password.wrapper,
  );

  let totp;
  let recovery;
  if (!isRegister) {
    totp = field("mfaCode", "totp_code", "text", {
      autocomplete: "one-time-code",
      inputmode: "numeric",
      maxlength: "32",
    });
    recovery = field("recoveryCode", "recovery_code", "text", { maxlength: "64" });
    form.append(
      element("details", {}, [
        element("summary", { textContent: `${t("mfaCode")} / ${t("recoveryCode")}` }),
        element("div", { className: "stack" }, [totp.wrapper, recovery.wrapper]),
      ]),
    );
  }

  const submit = element("button", {
    className: "button",
    type: "submit",
    textContent: t(isRegister ? "createAccount" : "login"),
  });
  form.append(submit);
  const toggle = element("p", { className: "muted" }, [
    document.createTextNode(t(isRegister ? "haveAccount" : "noAccount")),
    document.createTextNode(" "),
    element("a", {
      href: isRegister ? "#/login" : "#/register",
      textContent: t(isRegister ? "login" : "register"),
    }),
  ]);
  root.replaceChildren(
    element("section", { className: "card auth-card" }, [
      element("div", { className: "section-heading" }, [
        element("h1", { textContent: t(isRegister ? "registerTitle" : "signInTitle") }),
      ]),
      form,
      toggle,
    ]),
  );

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    errors.replaceChildren();
    submit.disabled = true;
    try {
      const credentials = {
        email: email.control.value.trim(),
        password: password.control.value,
      };
      if (isRegister) {
        await registerCandidate({
          ...credentials,
          full_name: fullName.control.value.trim(),
        });
      } else {
        if (totp.control.value.trim()) credentials.totp_code = totp.control.value.trim();
        if (recovery.control.value.trim()) credentials.recovery_code = recovery.control.value.trim();
        await signIn(credentials);
      }
      navigate(landingHash());
    } catch (error) {
      if (error.code === "invalid_mfa_code") form.querySelector("details")?.setAttribute("open", "");
      showMessage(errors, authErrorText(error), "error");
    } finally {
      submit.disabled = false;
    }
  });
}
