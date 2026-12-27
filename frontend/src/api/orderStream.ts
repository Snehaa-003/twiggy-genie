import type { OrderStatusPushEvent } from '../types/api';
import { ApiError, getApiBaseUrl, getStoredToken, notifyUnauthorized } from './client';

export interface OrderStreamHandlers {
  onStatusEvent: (event: OrderStatusPushEvent) => void;
  onStreamEnd?: (payload: { order_id?: string; status?: string; reason?: string }) => void;
  signal: AbortSignal;
}

function parseFrame(block: string): { event: string; id?: string; data: string } | null {
  let event = 'message';
  let id: string | undefined;
  const dataLines: string[] = [];

  for (const rawLine of block.split(/\r?\n/)) {
    const line = rawLine.trimEnd();
    if (!line || line.startsWith(':')) continue;
    if (line.startsWith('event:')) {
      event = line.slice(6).trim();
    } else if (line.startsWith('id:')) {
      id = line.slice(3).trim();
    } else if (line.startsWith('data:')) {
      dataLines.push(line.slice(5).trimStart());
    }
  }

  if (dataLines.length === 0) return null;
  return { event, id, data: dataLines.join('\n') };
}

const MAX_RETRIES = 5;

/**
 * Subscribe to authenticated live order lifecycle SSE updates (G3).
 * Automatically reconnects with ``Last-Event-ID`` on transient drops and stops
 * cleanly on terminal order status, 401/404, or AbortSignal cancellation.
 */
export async function subscribeOrderEvents(
  orderId: string,
  { onStatusEvent, onStreamEnd, signal }: OrderStreamHandlers,
): Promise<void> {
  let lastEventId: string | undefined;
  let attempt = 0;

  while (!signal.aborted) {
    const token = getStoredToken();
    if (!token) return;

    const headers: Record<string, string> = {
      Accept: 'text/event-stream',
      Authorization: `Bearer ${token}`,
    };
    if (lastEventId) {
      headers['Last-Event-ID'] = lastEventId;
    }

    const qs = lastEventId ? `?after_event_id=${encodeURIComponent(lastEventId)}` : '';
    let shouldReconnect = false;

    try {
      const response = await fetch(
        `${getApiBaseUrl()}/api/orders/${encodeURIComponent(orderId)}/events/stream${qs}`,
        { method: 'GET', headers, signal },
      );

      if (!response.ok) {
        if (response.status === 401) {
          notifyUnauthorized();
          return;
        }
        if (response.status === 404 || response.status === 403) {
          return;
        }
        throw new ApiError(response.status, 'STREAM_ERROR', 'Order status stream unavailable.');
      }

      if (!response.body) {
        return;
      }

      attempt = 0;
      const reader = response.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buffer = '';
      let endedCleanly = false;

      try {
        while (!signal.aborted) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });

          const parts = buffer.split(/\r?\n\r?\n/);
          buffer = parts.pop() ?? '';

          for (const block of parts) {
            const frame = parseFrame(block);
            if (!frame) continue;
            if (frame.id) {
              lastEventId = frame.id;
            }
            if (frame.event === 'order_status') {
              try {
                const payload = JSON.parse(frame.data) as OrderStatusPushEvent;
                if (payload.event_id) {
                  lastEventId = payload.event_id;
                }
                onStatusEvent(payload);
              } catch {
                // Skip malformed frame safely.
              }
            } else if (frame.event === 'stream_end') {
              endedCleanly = true;
              try {
                const end = JSON.parse(frame.data) as {
                  order_id?: string;
                  status?: string;
                  reason?: string;
                };
                onStreamEnd?.(end);
                // Reconnect seamlessly only on server max-window timeout.
                if (end.reason === 'timeout') {
                  endedCleanly = false;
                  shouldReconnect = true;
                }
              } catch {
                onStreamEnd?.({});
              }
            }
          }
        }
      } finally {
        reader.releaseLock();
      }

      if (endedCleanly || signal.aborted) {
        return;
      }
      shouldReconnect = true;
    } catch (err) {
      if (signal.aborted || (err instanceof DOMException && err.name === 'AbortError')) {
        return;
      }
      shouldReconnect = true;
    }

    if (!shouldReconnect || attempt >= MAX_RETRIES) {
      return;
    }
    const delayMs = Math.min(2000 * 2 ** attempt, 15000);
    attempt += 1;
    await new Promise<void>((resolve) => {
      const timer = window.setTimeout(resolve, delayMs);
      signal.addEventListener(
        'abort',
        () => {
          window.clearTimeout(timer);
          resolve();
        },
        { once: true },
      );
    });
  }
}
