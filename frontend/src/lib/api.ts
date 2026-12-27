import type {
  AddressCreatePayload,
  AddressResponse,
  ApiErrorEnvelope,
  CartResponse,
  EvalTokenResponse,
  GenieChatRequest,
  GenieChatResponse,
  OrderResponse,
  ProfilePayload,
  TokenResponse,
  UserResponse,
} from "./types";

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: unknown;

  constructor(status: number, code: string, message: string, details: unknown = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

type UnauthorizedHandler = () => void;

let unauthorizedHandler: UnauthorizedHandler | null = null;

export function setUnauthorizedHandler(handler: UnauthorizedHandler | null): void {
  unauthorizedHandler = handler;
}

function getBaseUrl(): string {
  const raw = process.env.NEXT_PUBLIC_API_URL ?? "";
  return raw.trim().replace(/\/+$/, "");
}

function isErrorEnvelope(value: unknown): value is ApiErrorEnvelope {
  if (!value || typeof value !== "object") return false;
  const err = (value as { error?: unknown }).error;
  if (!err || typeof err !== "object") return false;
  return typeof (err as { message?: unknown }).message === "string";
}

interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "DELETE";
  token?: string | null;
  body?: unknown;
  skipAuthRedirect?: boolean;
  signal?: AbortSignal;
}

async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const baseUrl = getBaseUrl();
  if (!baseUrl) {
    throw new ApiError(
      0,
      "missing_api_url",
      "NEXT_PUBLIC_API_URL is not configured. Check your environment settings."
    );
  }

  const headers: Record<string, string> = {};
  if (options.token) {
    headers.Authorization = `Bearer ${options.token}`;
  }
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }

  let response: Response;
  try {
    response = await fetch(`${baseUrl}${path}`, {
      method: options.method ?? "GET",
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      signal: options.signal,
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw err;
    }
    throw new ApiError(
      0,
      "network_error",
      "Network error: could not reach the server. Please check your connection and try again."
    );
  }

  if (response.status === 204) {
    return undefined as T;
  }

  let payload: unknown = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }

  if (!response.ok) {
    const code = isErrorEnvelope(payload) ? payload.error.code : `http_${response.status}`;
    const details = isErrorEnvelope(payload) ? payload.error.details ?? null : null;
    let message = isErrorEnvelope(payload)
      ? payload.error.message
      : `Request failed (HTTP ${response.status})`;

    if (response.status === 429) {
      message = "The assistant is rate limited right now. Please try again in a minute.";
    }

    if (response.status === 401 && !options.skipAuthRedirect && unauthorizedHandler) {
      unauthorizedHandler();
    }

    throw new ApiError(response.status, code, message, details);
  }

  return payload as T;
}

export function register(email: string, password: string): Promise<TokenResponse> {
  return apiRequest<TokenResponse>("/api/auth/register", {
    method: "POST",
    body: { email, password },
    skipAuthRedirect: true,
  });
}

export function login(email: string, password: string): Promise<TokenResponse> {
  return apiRequest<TokenResponse>("/api/auth/login", {
    method: "POST",
    body: { email, password },
    skipAuthRedirect: true,
  });
}

export function createEvalToken(profile: ProfilePayload): Promise<EvalTokenResponse> {
  return apiRequest<EvalTokenResponse>("/api/eval/token", {
    method: "POST",
    body: profile,
    skipAuthRedirect: true,
  });
}

export function getMe(token: string, signal?: AbortSignal): Promise<UserResponse> {
  return apiRequest<UserResponse>("/api/me", { token, signal });
}

export function getProfile(token: string, signal?: AbortSignal): Promise<ProfilePayload> {
  return apiRequest<ProfilePayload>("/api/me/profile", { token, signal });
}

export function putProfile(token: string, profile: ProfilePayload): Promise<ProfilePayload> {
  return apiRequest<ProfilePayload>("/api/me/profile", {
    method: "PUT",
    token,
    body: profile,
  });
}

export function listAddresses(token: string, signal?: AbortSignal): Promise<AddressResponse[]> {
  return apiRequest<AddressResponse[]>("/api/me/addresses", { token, signal });
}

export function createAddress(
  token: string,
  payload: AddressCreatePayload
): Promise<AddressResponse> {
  return apiRequest<AddressResponse>("/api/me/addresses", {
    method: "POST",
    token,
    body: payload,
  });
}

export function deleteAddress(token: string, addressId: string): Promise<void> {
  return apiRequest<void>(`/api/me/addresses/${encodeURIComponent(addressId)}`, {
    method: "DELETE",
    token,
  });
}

export function getCart(token: string, signal?: AbortSignal): Promise<CartResponse> {
  return apiRequest<CartResponse>("/api/cart", { token, signal });
}

export function listOrders(token: string, signal?: AbortSignal): Promise<OrderResponse[]> {
  return apiRequest<OrderResponse[]>("/api/orders", { token, signal });
}

export function getOrder(
  token: string,
  orderId: string,
  signal?: AbortSignal
): Promise<OrderResponse> {
  return apiRequest<OrderResponse>(`/api/orders/${encodeURIComponent(orderId)}`, {
    token,
    signal,
  });
}

export function cancelOrder(
  token: string,
  orderId: string,
  reason?: string
): Promise<OrderResponse> {
  return apiRequest<OrderResponse>(`/api/orders/${encodeURIComponent(orderId)}/cancel`, {
    method: "POST",
    token,
    body: reason ? { reason } : {},
  });
}

export function sendChat(
  token: string,
  payload: GenieChatRequest
): Promise<GenieChatResponse> {
  return apiRequest<GenieChatResponse>("/api/genie/chat", {
    method: "POST",
    token,
    body: payload,
  });
}
