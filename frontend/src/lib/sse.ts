import { API_BASE_URL } from "@/lib/api";
import { useAuthStore } from "@/lib/auth-store";

export interface SSEEventFrame {
  event: string;
  data: unknown;
}

/**
 * Authenticated fetch-based SSE reader so JWT stays strictly in Authorization header
 * (never leaked into query strings or server access logs).
 */
export async function readSSEStream(
  path: string,
  options: {
    method?: "GET" | "POST";
    body?: unknown;
    signal?: AbortSignal;
    onEvent: (frame: SSEEventFrame) => void;
    onError?: (err: Error) => void;
  }
): Promise<void> {
  const token = useAuthStore.getState().token;
  const headers = new Headers({ Accept: "text/event-stream" });
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (options.body !== undefined) {
    headers.set("Content-Type", "application/json");
  }

  try {
    const resp = await fetch(`${API_BASE_URL}${path}`, {
      method: options.method || "GET",
      headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      signal: options.signal,
    });

    if (!resp.ok || !resp.body) {
      throw new Error(`SSE 连接失败（HTTP ${resp.status}）`);
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      const chunks = buffer.split("\n\n");
      buffer = chunks.pop() || "";

      for (const rawBlock of chunks) {
        let eventName = "message";
        const dataLines: string[] = [];
        for (const line of rawBlock.split("\n")) {
          if (line.startsWith("event:")) {
            eventName = line.slice(6).trim();
          } else if (line.startsWith("data:")) {
            dataLines.push(line.slice(5).trim());
          }
        }
        if (dataLines.length === 0) continue;
        const dataRaw = dataLines.join("\n");
        let parsed: unknown = dataRaw;
        try {
          parsed = JSON.parse(dataRaw);
        } catch {
          // keep plain text
        }
        options.onEvent({ event: eventName, data: parsed });
      }
    }
  } catch (err) {
    if (options.signal?.aborted) return;
    options.onError?.(err instanceof Error ? err : new Error(String(err)));
  }
}
