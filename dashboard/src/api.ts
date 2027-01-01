export interface AuthConfig {
  mode: "admin_key" | "bearer";
  token: string;
}

const AUTH_STORAGE_KEY = "llm_bifrost_admin_auth";

export function loadAuth(): AuthConfig | null {
  try {
    const raw = sessionStorage.getItem(AUTH_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as AuthConfig;
    return parsed?.token ? parsed : null;
  } catch {
    return null;
  }
}

export function saveAuth(auth: AuthConfig | null): void {
  if (!auth) {
    sessionStorage.removeItem(AUTH_STORAGE_KEY);
    return;
  }
  sessionStorage.setItem(AUTH_STORAGE_KEY, JSON.stringify(auth));
}

export async function apiFetch<T>(
  path: string,
  auth: AuthConfig | null,
  init?: RequestInit
): Promise<T> {
  const headers = new Headers(init?.headers);
  headers.set("Content-Type", "application/json");
  if (auth?.token) {
    if (auth.mode === "bearer") {
      headers.set("Authorization", `Bearer ${auth.token}`);
    } else {
      headers.set("X-Admin-Key", auth.token);
    }
  }
  const resp = await fetch(path, { ...init, headers });
  if (!resp.ok) {
    const text = await resp.text();
    throw new Error(`HTTP ${resp.status}: ${text || resp.statusText}`);
  }
  if (resp.status === 204) {
    return undefined as T;
  }
  return (await resp.json()) as T;
}
