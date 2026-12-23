const BOOLEAN_ATTRIBUTES = new Set(["checked", "disabled", "hidden", "multiple", "required", "selected"]);

export function element(tagName, attributes = {}, children = []) {
  const node = document.createElement(tagName);
  for (const [key, value] of Object.entries(attributes)) {
    if (value === undefined || value === null || key.toLowerCase().startsWith("on")) {
      if (key.toLowerCase().startsWith("on")) throw new TypeError("event_handlers_must_use_addEventListener");
      continue;
    }
    if (key === "className") {
      node.className = String(value);
    } else if (key === "textContent") {
      node.textContent = String(value);
    } else if (key === "value") {
      node.value = String(value);
    } else if (key === "dataset") {
      for (const [dataKey, dataValue] of Object.entries(value)) {
        node.dataset[dataKey] = String(dataValue);
      }
    } else if (BOOLEAN_ATTRIBUTES.has(key)) {
      node.toggleAttribute(key, Boolean(value));
    } else {
      node.setAttribute(key, String(value));
    }
  }
  append(node, children);
  return node;
}

export function append(parent, children) {
  const list = Array.isArray(children) ? children : [children];
  for (const child of list) {
    if (child === undefined || child === null || child === false) continue;
    if (child instanceof Node) {
      parent.append(child);
    } else {
      parent.append(document.createTextNode(String(child)));
    }
  }
  return parent;
}

export function escapeHTML(value) {
  return String(value).replace(/[&<>"']/g, (character) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[character]);
}

export function showMessage(container, message, kind = "info") {
  const banner = element("div", {
    className: `banner banner-${kind}`,
    role: kind === "error" ? "alert" : "status",
    textContent: message,
  });
  container.replaceChildren(banner);
  return banner;
}

export function clearMessage(container) {
  container.replaceChildren();
}

export function toast(message, kind = "info") {
  const region = document.getElementById("toast-region");
  if (!region) return;
  const item = element("div", {
    className: `toast notice-${kind}`,
    role: kind === "error" ? "alert" : "status",
    textContent: message,
  });
  region.append(item);
  window.setTimeout(() => item.remove(), 6000);
}

export function createModal({ title, body, closeLabel = "Close", onClose }) {
  const root = document.getElementById("modal-root");
  if (!root) throw new Error("modal_root_missing");
  const previousFocus = document.activeElement;
  const backdrop = element("div", { className: "modal-backdrop" });
  const dialog = element("section", {
    className: "modal",
    role: "dialog",
    "aria-modal": "true",
    "aria-labelledby": "modal-title",
    tabindex: "-1",
  });
  const heading = element("h2", { id: "modal-title", textContent: title });
  const closeButton = element("button", {
    className: "button button-quiet button-small",
    type: "button",
    "aria-label": closeLabel,
    textContent: "×",
  });
  const header = element("div", { className: "modal-header" }, [heading, closeButton]);
  const content = element("div", { className: "modal-content" }, body);
  dialog.append(header, content);
  backdrop.append(dialog);
  root.replaceChildren(backdrop);

  const close = () => {
    root.replaceChildren();
    document.removeEventListener("keydown", onKeyDown, true);
    if (previousFocus instanceof HTMLElement) previousFocus.focus();
    onClose?.();
  };
  const focusable = () => [...dialog.querySelectorAll(
    'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
  )].filter((item) => !item.hidden && item.getAttribute("aria-hidden") !== "true" && item.getClientRects().length > 0);
  const onKeyDown = (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      close();
      return;
    }
    if (event.key !== "Tab") return;
    const items = focusable();
    if (!items.length) {
      event.preventDefault();
      dialog.focus();
      return;
    }
    const first = items[0];
    const last = items[items.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  };
  closeButton.addEventListener("click", close);
  backdrop.addEventListener("click", (event) => {
    if (event.target === backdrop) close();
  });
  document.addEventListener("keydown", onKeyDown, true);
  (focusable()[0] || dialog).focus();
  return { close, dialog, content };
}
