export interface ApiClientOptions {
  baseUrl: string;
  getToken: () => string | undefined;
}

export function createApiClient(opts: ApiClientOptions) {
  async function request<T>(path: string, init?: RequestInit): Promise<T> {
    const token = opts.getToken();
    const res = await fetch(`${opts.baseUrl}${path}`, {
      ...init,
      headers: {
        "content-type": "application/json",
        ...(token ? { authorization: `Bearer ${token}` } : {}),
        ...init?.headers,
      },
    });
    if (res.status === 404) throw new Error("Not found (may be another tenant's record)");
    if (res.status === 409) throw new Error("Conflict — reload and retry");
    if (!res.ok) throw new Error(`Request failed: ${res.status}`);
    return (await res.json()) as T;
  }

  return {
    getDocument: <T>(entity: string, id: string, _opts?: { signal?: AbortSignal }): Promise<T> =>
      request<T>(`/api/v1/resource/${entity}/${id}`),
    toast: (msg: string): void => console.log(`[toast] ${msg}`),
    refresh: (): void => {},
  };
}
