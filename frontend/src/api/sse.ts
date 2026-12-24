import type { SseEvent } from '../types/api';
import { ApiError, getApiBaseUrl, getStoredToken, parseApiError, setUnauthorizedHandler } from './client';

let onAuthExpired: (() => void) | null = null;

export function registerSseAuthExpired(handler: (() => void) | null): void {
  onAuthExpired = handler;
  setUnauthorizedHandler(handler);
}

/**
 * Parse one SSE frame (`event: ...\ndata: ...`) safely.
 * Returns null if the block is empty or unparseable.
 */
function parseSseBlock(block: string): SseEvent | null {
  let eventName = '';
  const dataLines: string[] = [];

  for (const rawLine of block.split(/\r?\n/)) {
    const line = rawLine.trimEnd();
    if (!line || line.startsWith(':')) continue;
    if (line.startsWith('event:')) {
      eventName = line.slice(6).trim();
    } else if (line.startsWith('data:')) {
      dataLines.push(line.slice(5).trimStart());
    }
  }

  if (!eventName || dataLines.length === 0) {
    return null;
  }

  try {
    const parsed = JSON.parse(dataLines.join('\n')) as Record<string, unknown>;
    return { event: eventName, data: parsed } as SseEvent;
  } catch {
    return null;
  }
}

export async function streamChat(
  payload: { message: string; conversation_id?: string | null },
  onEvent: (event: SseEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const token = getStoredToken();
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    Accept: 'text/event-stream',
  };
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }

  let response: Response;
  try {
    response = await fetch(`${getApiBaseUrl()}/api/chat/stream`, {
      method: 'POST',
      headers,
      body: JSON.stringify({
        message: payload.message,
        conversation_id: payload.conversation_id ?? undefined,
      }),
      signal,
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === 'AbortError') {
      throw err;
    }
    throw new ApiError(0, 'NETWORK_ERROR', 'Connection to Genie interrupted. Please check the backend server.');
  }

  if (!response.ok) {
    const apiErr = await parseApiError(response);
    if (response.status === 401 && onAuthExpired) {
      onAuthExpired();
    }
    throw apiErr;
  }

  if (!response.body) {
    throw new ApiError(0, 'STREAM_UNAVAILABLE', 'Streaming response body was unavailable.');
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      const parts = buffer.split(/\r?\n\r?\n/);
      buffer = parts.pop() ?? '';

      for (const block of parts) {
        const evt = parseSseBlock(block);
        if (evt) {
          onEvent(evt);
        }
      }
    }

    // Flush any trailing buffered event.
    if (buffer.trim()) {
      const evt = parseSseBlock(buffer);
      if (evt) {
        onEvent(evt);
      }
    }
  } finally {
    reader.releaseLock();
  }
}
