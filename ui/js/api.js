const API_ROOT = "/v1";
const SAFE_METHODS = new Set(["GET", "HEAD", "OPTIONS"]);
const CSRF_EXEMPT_PATHS = new Set(["/v1/auth/login", "/v1/auth/register"]);
let csrfToken = "";

const STATUS_CODES = {
  401: "unauthorized",
  403: "forbidden",
  404: "not_found",
  409: "conflict",
  413: "upload_too_large",
  422: "invalid_request",
  429: "rate_limited",
};

export class ApiError extends Error {
  constructor({ status, code, detail, retryAfter, response }) {
    super(code || STATUS_CODES[status] || "request_failed");
    this.name = "ApiError";
    this.status = status;
    this.code = code || STATUS_CODES[status] || "request_failed";
    this.detail = detail;
    this.retryAfter = retryAfter;
    this.response = response;
  }
}

export function setCsrfToken(token) {
  csrfToken = typeof token === "string" ? token : "";
}

export function hasCsrfToken() {
  return csrfToken.length > 0;
}

export function makeIdempotencyKey() {
  if (typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function responseCode(detail, status) {
  if (detail && typeof detail === "object" && typeof detail.code === "string") {
    return detail.code;
  }
  if (typeof detail === "string" && detail.length < 120) {
    return detail;
  }
  return STATUS_CODES[status] || "request_failed";
}

async function readResponse(response) {
  if (response.status === 204) {
    return null;
  }
  const contentType = response.headers.get("content-type") || "";
  if (!contentType.includes("application/json")) {
    return null;
  }
  const text = await response.text();
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch (error) {
    if (error instanceof SyntaxError) {
      throw new ApiError({
        status: response.status,
        code: "invalid_json_response",
        detail: null,
        response,
      });
    }
    throw error;
  }
}

export async function api(path, options = {}) {
  if (typeof path !== "string" || !path.startsWith(`${API_ROOT}/`)) {
    throw new TypeError("api_path_must_be_same_origin_v1");
  }

  const method = String(options.method || "GET").toUpperCase();
  if (
    !SAFE_METHODS.has(method)
    && !csrfToken
    && !CSRF_EXEMPT_PATHS.has(path)
  ) {
    throw new ApiError({
      status: 0,
      code: "csrf_token_unavailable",
      detail: null,
      response: null,
    });
  }
  const headers = new Headers(options.headers || {});
  headers.set("Accept", "application/json");
  const isForm = options.formData instanceof FormData;
  let body;

  if (options.formData instanceof FormData) {
    body = options.formData;
  } else if (options.body !== undefined) {
    headers.set("Content-Type", "application/json");
    body = JSON.stringify(options.body);
  }

  if (!SAFE_METHODS.has(method) && csrfToken) {
    headers.set("X-CSRF-Token", csrfToken);
  }
  if (options.idempotencyKey) {
    headers.set("Idempotency-Key", options.idempotencyKey);
  }

  const response = await fetch(path, {
    method,
    headers,
    body,
    credentials: "same-origin",
    cache: path.startsWith(`${API_ROOT}/`) ? "no-store" : "default",
    redirect: "error",
  });
  const data = await readResponse(response);

  if (!response.ok) {
    const detail = data && Object.hasOwn(data, "detail") ? data.detail : null;
    throw new ApiError({
      status: response.status,
      code: responseCode(detail, response.status),
      detail,
      retryAfter: response.headers.get("Retry-After"),
      response,
    });
  }

  return data;
}
