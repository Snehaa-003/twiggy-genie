import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react';
import { apiRequest } from '../api/client';
import { subscribeOrderEvents } from '../api/orderStream';
import { streamChat } from '../api/sse';
import { CartSummaryBox } from '../components/CartSummaryBox';
import { CheckoutPreviewCard } from '../components/CheckoutPreviewCard';
import { SafeMarkdown } from '../components/SafeMarkdown';
import { ToolActivityPanel } from '../components/ToolActivityPanel';
import { VoiceHeaderControls, VoiceStatusBanner } from '../components/VoiceControls';
import { useAuth } from '../context/AuthContext';
import { useCart } from '../context/CartContext';
import { useVoiceAssistant } from '../hooks/useVoiceAssistant';
import type {
  ChatMetrics,
  ConversationDetailResponse,
  ConversationListResponse,
  ConversationSummary,
  OrderListResponse,
  OrderStatusPushEvent,
  PendingCheckoutView,
  ToolTraceItem,
} from '../types/api';
import {
  dietLabel,
  formatAllergen,
  formatDateTime,
  formatINR,
  friendlyToolLabel,
} from '../utils/format';

interface UiMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  toolTraces: ToolTraceItem[];
  needsClarification?: boolean;
  errorText?: string;
  metrics?: ChatMetrics;
  orderPlaced?: Record<string, unknown> | null;
}

interface GeniePageProps {
  queuedPrompt: string | null;
  onQueuedPromptConsumed: () => void;
  onGoToOrders: () => void;
}

const CART_REFRESH_TOOLS = new Set([
  'add_to_cart',
  'update_cart_item',
  'remove_from_cart',
  'clear_cart',
  'view_cart',
  'place_order',
]);

export function GeniePage({
  queuedPrompt,
  onQueuedPromptConsumed,
  onGoToOrders,
}: GeniePageProps) {
  const { user } = useAuth();
  const { cart, refreshCart } = useCart();

  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [activeConvId, setActiveConvId] = useState<string | null>(null);
  const [messages, setMessages] = useState<UiMessage[]>([]);
  const [pendingCheckout, setPendingCheckout] = useState<PendingCheckoutView | null>(null);
  const [input, setInput] = useState('');
  const [streaming, setStreaming] = useState(false);
  const [liveStatus, setLiveStatus] = useState<string | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [debugMode, setDebugMode] = useState(false);
  const [liveOrderId, setLiveOrderId] = useState<string | null>(null);
  const [orderUpdates, setOrderUpdates] = useState<OrderStatusPushEvent[]>([]);

  const abortRef = useRef<AbortController | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const baseInputBeforeVoiceRef = useRef('');
  const seenOrderEventIdsRef = useRef<Set<string>>(new Set());

  const voice = useVoiceAssistant({
    onTranscriptCommit: (transcript) => {
      const prefix = baseInputBeforeVoiceRef.current.trim();
      setInput(prefix ? `${prefix} ${transcript}` : transcript);
    },
  });
  const { stopSpeaking, cancelListening, speak } = voice;

  const scrollToBottom = useCallback(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }, []);

  useEffect(() => {
    scrollToBottom();
  }, [messages, pendingCheckout, liveStatus, scrollToBottom]);

  const loadConversations = useCallback(async () => {
    setListError(null);
    try {
      const res = await apiRequest<ConversationListResponse>(
        '/api/chat/conversations?limit=30&offset=0',
      );
      setConversations(res.conversations);
    } catch (err) {
      setListError(err instanceof Error ? err.message : 'Could not load conversations.');
    }
  }, []);

  useEffect(() => {
    void loadConversations();
  }, [loadConversations]);

  // Attach to the user's most recent active (non-terminal) order on mount for live SSE tracking (G3).
  useEffect(() => {
    let cancelled = false;
    apiRequest<OrderListResponse>('/api/orders?limit=5&offset=0')
      .then((res) => {
        if (cancelled) return;
        const active = res.orders.find(
          (o) => o.status !== 'DELIVERED' && o.status !== 'CANCELLED',
        );
        if (active) {
          setLiveOrderId((prev) => prev ?? active.order_id);
        }
      })
      .catch(() => {
        // Non-blocking: live order feed fails softly without disturbing chat.
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // Subscribe to authenticated SSE order lifecycle updates without interrupting Gemini chat or voice.
  useEffect(() => {
    if (!liveOrderId) return;
    const controller = new AbortController();
    void subscribeOrderEvents(liveOrderId, {
      signal: controller.signal,
      onStatusEvent: (ev) => {
        if (seenOrderEventIdsRef.current.has(ev.event_id)) {
          return;
        }
        seenOrderEventIdsRef.current.add(ev.event_id);
        setOrderUpdates((prev) => [...prev, ev]);
      },
      onStreamEnd: (end) => {
        if (end.reason === 'terminal_status') {
          setLiveOrderId((curr) => (curr === liveOrderId ? null : curr));
        }
      },
    });
    return () => {
      controller.abort();
    };
  }, [liveOrderId]);

  const openConversation = async (convId: string) => {
    if (streaming) return;
    stopSpeaking();
    cancelListening();
    setListError(null);
    try {
      const detail = await apiRequest<ConversationDetailResponse>(
        `/api/chat/conversations/${encodeURIComponent(convId)}`,
      );
      setActiveConvId(detail.id);
      setPendingCheckout(detail.pending_checkout ?? null);

      const rebuilt: UiMessage[] = [];
      for (const m of detail.messages) {
        if (m.role === 'tool') continue;
        const traces: ToolTraceItem[] =
          m.role === 'assistant' && Array.isArray(m.tool_calls_json)
            ? (m.tool_calls_json as unknown as ToolTraceItem[])
            : [];
        rebuilt.push({
          id: m.id,
          role: m.role,
          content: m.content,
          toolTraces: traces,
        });
      }
      setMessages(rebuilt);
      void refreshCart();
    } catch (err) {
      setListError(err instanceof Error ? err.message : 'Failed to open conversation.');
    }
  };

  const handleNewChat = () => {
    abortRef.current?.abort();
    stopSpeaking();
    cancelListening();
    setActiveConvId(null);
    setMessages([]);
    setPendingCheckout(null);
    setLiveStatus(null);
  };

  const handleDeleteConversation = async (convId: string) => {
    try {
      await apiRequest(`/api/chat/conversations/${encodeURIComponent(convId)}`, {
        method: 'DELETE',
      });
      if (activeConvId === convId) {
        handleNewChat();
      }
      await loadConversations();
    } catch (err) {
      setListError(err instanceof Error ? err.message : 'Could not delete conversation.');
    }
  };

  const sendMessage = useCallback(
    async (text: string) => {
      const cleaned = text.trim();
      if (!cleaned || streaming) return;

      // Cancel any ongoing speech or active recording when starting a new turn.
      stopSpeaking();
      cancelListening();
      baseInputBeforeVoiceRef.current = '';

      const userMsgId = `local-u-${Date.now()}`;
      const assistantMsgId = `local-a-${Date.now()}`;
      setInput('');
      setStreaming(true);
      setLiveStatus('Thinking…');

      setMessages((prev) => [
        ...prev,
        { id: userMsgId, role: 'user', content: cleaned, toolTraces: [] },
        { id: assistantMsgId, role: 'assistant', content: '', toolTraces: [] },
      ]);

      const controller = new AbortController();
      abortRef.current = controller;
      let needsCartRefresh = false;

      try {
        await streamChat(
          { message: cleaned, conversation_id: activeConvId },
          (evt) => {
            switch (evt.event) {
              case 'message_start':
                setActiveConvId(evt.data.conversation_id);
                break;

              case 'tool_call':
                setLiveStatus(`${friendlyToolLabel(evt.data.tool_name, true)}…`);
                setMessages((prev) =>
                  prev.map((m) =>
                    m.id === assistantMsgId
                      ? {
                          ...m,
                          toolTraces: [
                            ...m.toolTraces,
                            {
                              tool_name: evt.data.tool_name,
                              arguments: evt.data.arguments,
                              status: 'ok',
                              summary: { state: 'running' },
                              latency_ms: 0,
                            },
                          ],
                        }
                      : m,
                  ),
                );
                break;

              case 'tool_result':
                if (CART_REFRESH_TOOLS.has(evt.data.tool_name)) {
                  needsCartRefresh = true;
                  void refreshCart();
                }
                setLiveStatus(null);
                setMessages((prev) =>
                  prev.map((m) => {
                    if (m.id !== assistantMsgId) return m;
                    const traces = [...m.toolTraces];
                    const matchIdx = traces.findIndex(
                      (t) =>
                        t.tool_name === evt.data.tool_name &&
                        t.summary &&
                        (t.summary as Record<string, unknown>).state === 'running',
                    );
                    const updatedTrace: ToolTraceItem = {
                      tool_name: evt.data.tool_name,
                      arguments: matchIdx >= 0 ? traces[matchIdx].arguments : {},
                      status: evt.data.status,
                      summary: evt.data.summary,
                      latency_ms: evt.data.latency_ms ?? 0,
                    };
                    if (matchIdx >= 0) {
                      traces[matchIdx] = updatedTrace;
                    } else {
                      traces.push(updatedTrace);
                    }
                    return { ...m, toolTraces: traces };
                  }),
                );
                break;

              case 'checkout_preview':
                setPendingCheckout(evt.data);
                needsCartRefresh = true;
                void refreshCart();
                break;

              case 'text_delta':
                setLiveStatus(null);
                setMessages((prev) =>
                  prev.map((m) =>
                    m.id === assistantMsgId ? { ...m, content: m.content + evt.data.delta } : m,
                  ),
                );
                break;

              case 'clarification':
                setMessages((prev) =>
                  prev.map((m) =>
                    m.id === assistantMsgId ? { ...m, needsClarification: true } : m,
                  ),
                );
                break;

              case 'error':
                setMessages((prev) =>
                  prev.map((m) =>
                    m.id === assistantMsgId
                      ? { ...m, errorText: `${evt.data.code}: ${evt.data.message}` }
                      : m,
                  ),
                );
                break;

              case 'message_complete':
                setActiveConvId(evt.data.conversation_id);
                setPendingCheckout(evt.data.pending_checkout ?? null);
                setMessages((prev) =>
                  prev.map((m) =>
                    m.id === assistantMsgId
                      ? {
                          ...m,
                          id: evt.data.message_id,
                          content: evt.data.reply,
                          toolTraces: evt.data.tool_traces,
                          needsClarification: evt.data.needs_clarification,
                          orderPlaced: evt.data.order_placed ?? null,
                          metrics: evt.data.metrics,
                        }
                      : m,
                  ),
                );
                if (evt.data.order_placed) {
                  needsCartRefresh = true;
                  const placedId = evt.data.order_placed.order_id;
                  if (typeof placedId === 'string' && placedId) {
                    seenOrderEventIdsRef.current.clear();
                    setOrderUpdates([]);
                    setLiveOrderId(placedId);
                  }
                }
                speak(evt.data.reply, evt.data.message_id);
                break;
            }
          },
          controller.signal,
        );
      } catch (err) {
        if (!(err instanceof DOMException && err.name === 'AbortError')) {
          const message =
            err instanceof Error
              ? err.message
              : 'Network interruption while streaming reply. Your conversation is preserved.';
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantMsgId
                ? {
                    ...m,
                    content: m.content || 'Connection interrupted before the reply finished.',
                    errorText: message,
                  }
                : m,
            ),
          );
        }
      } finally {
        setStreaming(false);
        setLiveStatus(null);
        abortRef.current = null;
        if (needsCartRefresh) {
          void refreshCart();
        }
        void loadConversations();
      }
    },
    [activeConvId, streaming, refreshCart, loadConversations, stopSpeaking, cancelListening, speak],
  );

  useEffect(() => {
    if (queuedPrompt && !streaming) {
      const prompt = queuedPrompt;
      onQueuedPromptConsumed();
      void sendMessage(prompt);
    }
  }, [queuedPrompt, streaming, onQueuedPromptConsumed, sendMessage]);

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    void sendMessage(input);
  };

  const starterPrompts = [
    `Find vegetarian restaurants in ${user?.city ?? 'Bengaluru'}`,
    'Show me something spicy under ₹300',
    'Get me a light Jain lunch',
    'Checkout my cart',
  ];

  return (
    <div className="genie-layout">
      {/* Left: Conversation history */}
      <aside className="card conv-sidebar" aria-label="Conversation history">
        <button type="button" className="btn btn-primary btn-sm" onClick={handleNewChat}>
          + New chat
        </button>

        {listError && <div className="alert alert-error" style={{ fontSize: '0.82rem' }}>{listError}</div>}

        {conversations.length === 0 ? (
          <p className="muted" style={{ margin: '0.4rem 0' }}>
            No past conversations yet.
          </p>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.3rem' }}>
            {conversations.map((conv) => (
              <div
                key={conv.id}
                className={`conv-item ${activeConvId === conv.id ? 'active' : ''}`}
              >
                <button
                  type="button"
                  style={{
                    border: 'none',
                    background: 'none',
                    textAlign: 'left',
                    flex: 1,
                    minWidth: 0,
                    cursor: 'pointer',
                    padding: 0,
                  }}
                  onClick={() => void openConversation(conv.id)}
                >
                  <div
                    style={{
                      fontSize: '0.85rem',
                      fontWeight: 600,
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                      whiteSpace: 'nowrap',
                    }}
                  >
                    {conv.title}
                  </div>
                  <div className="muted" style={{ fontSize: '0.73rem' }}>
                    {conv.message_count} msgs · {formatDateTime(conv.updated_at)}
                    {conv.has_pending_checkout ? ' · Preview active' : ''}
                  </div>
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-sm"
                  aria-label={`Delete conversation ${conv.title}`}
                  onClick={() => void handleDeleteConversation(conv.id)}
                >
                  ×
                </button>
              </div>
            ))}
          </div>
        )}
      </aside>

      {/* Center: Streaming Genie chat */}
      <section className="card chat-panel" aria-label="Genie chat">
        <div className="chat-header">
          <div>
            <h2 style={{ fontSize: '1.08rem' }}>Genie Assistant</h2>
            <div className="muted" style={{ fontSize: '0.78rem' }}>
              Profile active: <strong>{user ? dietLabel(user.diet) : ''}</strong> · {user?.city}
              {user?.allergens.length ? ` · No ${user.allergens.map(formatAllergen).join(', ')}` : ''}
              {user?.budget ? ` · Budget ${formatINR(user.budget)}` : ''}
            </div>
          </div>
          <div className="chat-header-actions">
            <VoiceHeaderControls
              lang={voice.lang}
              onLangChange={voice.setLang}
              ttsSupported={voice.ttsSupported}
              muted={voice.muted}
              onToggleMute={voice.toggleMute}
              speaking={voice.speaking}
              paused={voice.paused}
              onPause={voice.pauseSpeaking}
              onResume={voice.resumeSpeaking}
              onStopSpeaking={voice.stopSpeaking}
              disabled={voice.listening}
            />
            {liveStatus && <span className="badge badge-info">{liveStatus}</span>}
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              style={{ fontSize: '0.75rem' }}
              aria-pressed={debugMode}
              onClick={() => setDebugMode((v) => !v)}
            >
              {debugMode ? 'Hide debug' : 'Debug'}
            </button>
          </div>
        </div>

        <div className="chat-messages" role="log" aria-live="polite">
          {messages.length === 0 ? (
            <div className="empty-state" style={{ margin: 'auto', maxWidth: '460px' }}>
              <h3 style={{ marginBottom: '0.4rem' }}>What are you craving today?</h3>
              <p className="muted" style={{ margin: 0 }}>
                Genie searches real restaurants through MCP, enforces your diet and allergen rules in the backend, and always asks before placing an order.
              </p>
              <div className="starter-grid">
                {starterPrompts.map((prompt) => (
                  <button
                    key={prompt}
                    type="button"
                    className="starter-btn"
                    disabled={streaming}
                    onClick={() => void sendMessage(prompt)}
                  >
                    {prompt}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            messages.map((msg) => (
              <div key={msg.id} className={`msg-row ${msg.role}`}>
                <div className="msg-bubble">
                  {msg.role === 'assistant' ? (
                    msg.content ? (
                      <SafeMarkdown text={msg.content} />
                    ) : streaming ? (
                      '…'
                    ) : null
                  ) : (
                    msg.content
                  )}
                </div>

                {msg.needsClarification && (
                  <span className="badge badge-info" style={{ marginTop: '0.3rem' }}>
                    Clarification needed
                  </span>
                )}

                {msg.errorText && (
                  <div className="alert alert-error" style={{ marginTop: '0.35rem', fontSize: '0.82rem' }}>
                    {msg.errorText}
                  </div>
                )}

                {msg.toolTraces.length > 0 && (
                  <ToolActivityPanel traces={msg.toolTraces} debugMode={debugMode} />
                )}

                {msg.orderPlaced && (
                  <div className="alert alert-success" style={{ marginTop: '0.4rem', width: '100%' }}>
                    <strong>Order placed!</strong>{' '}
                    {String(msg.orderPlaced.order_number || '')} ·{' '}
                    {formatINR(Number(msg.orderPlaced.total_amount ?? 0))} · Status:{' '}
                    {String(msg.orderPlaced.status || 'PLACED')}{' '}
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      style={{ marginLeft: '0.5rem' }}
                      onClick={onGoToOrders}
                    >
                      Track order
                    </button>
                  </div>
                )}

                {debugMode && msg.metrics && (
                  <div className="msg-meta">
                    {msg.metrics.model} · {msg.metrics.latency_ms}ms · {msg.metrics.tool_call_count} tool(s)
                  </div>
                )}
              </div>
            ))
          )}

          {pendingCheckout && (
            <>
              {cart && !cart.is_empty && cart.total_amount !== pendingCheckout.total_amount && (
                <div className="alert alert-warn" style={{ fontSize: '0.84rem' }}>
                  Your cart changed (now {formatINR(cart.total_amount)}) since this preview ({formatINR(pendingCheckout.total_amount)}). Request a fresh preview before confirming.
                </div>
              )}
              <CheckoutPreviewCard
                preview={pendingCheckout}
                disabled={streaming}
                onSendConfirmationMessage={(msg) => void sendMessage(msg)}
              />
            </>
          )}

          {orderUpdates.length > 0 && (
            <div className="system-order-updates" role="status" aria-live="polite" aria-label="Live order updates">
              {orderUpdates.map((ev) => {
                const statusClass =
                  ev.status === 'DELIVERED'
                    ? 'is-delivered'
                    : ev.status === 'CANCELLED'
                      ? 'is-cancelled'
                      : '';
                return (
                  <div key={ev.event_id} className={`system-order-update ${statusClass}`}>
                    <div className="system-order-update-head">
                      <span className="system-order-pill">System · Live Order Update</span>
                      <span className="muted" style={{ fontSize: '0.75rem' }}>
                        {formatDateTime(ev.created_at)}
                      </span>
                    </div>
                    <div>
                      <strong>{ev.order_number}</strong> — <strong>{ev.status.replace(/_/g, ' ')}</strong>
                      {ev.note ? `: ${ev.note}` : ''}
                    </div>
                    <div>
                      <button type="button" className="btn btn-ghost btn-sm" onClick={onGoToOrders}>
                        View in Orders
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          <div ref={bottomRef} />
        </div>

        <VoiceStatusBanner
          sttSupported={voice.sttSupported}
          listening={voice.listening}
          interimTranscript={voice.interimTranscript}
          voiceError={voice.voiceError}
          lang={voice.lang}
          onDismissError={voice.clearVoiceError}
          onStopListening={voice.stopListening}
          onCancelListening={voice.cancelListening}
        />

        <form className="chat-composer" onSubmit={handleSubmit}>
          <label htmlFor="chat-input" className="muted" style={{ position: 'absolute', left: '-9999px' }}>
            Message Twiggy Genie
          </label>
          <textarea
            id="chat-input"
            className="textarea"
            rows={2}
            placeholder={
              voice.listening
                ? 'Listening… your transcript will appear here to review before sending'
                : 'Ask Genie in English, Hindi, or Hinglish… (Enter to send)'
            }
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                void sendMessage(input);
              }
            }}
            disabled={streaming}
            maxLength={1000}
            style={{ resize: 'none' }}
          />
          <button
            type="button"
            className={`btn voice-mic-btn ${voice.listening ? 'is-listening' : 'btn-secondary'}`}
            onClick={() => {
              if (voice.listening) {
                voice.stopListening();
              } else {
                baseInputBeforeVoiceRef.current = input;
                voice.startListening();
              }
            }}
            disabled={streaming || !voice.sttSupported}
            aria-label={voice.listening ? 'Stop voice recording' : 'Start voice input'}
            aria-pressed={voice.listening}
            title={
              !voice.sttSupported
                ? 'Voice input is not supported in this browser'
                : voice.listening
                  ? 'Stop listening'
                  : `Speak (${voice.lang === 'hi-IN' ? 'Hindi' : 'English / Hinglish'})`
            }
          >
            {voice.listening ? '⏹ Stop' : '🎤 Mic'}
          </button>
          {streaming ? (
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => abortRef.current?.abort()}
            >
              Stop
            </button>
          ) : (
            <button type="submit" className="btn btn-primary" disabled={!input.trim()}>
              Send
            </button>
          )}
        </form>
      </section>

      {/* Right: Desktop Live Cart summary */}
      <aside className="card genie-cart-col" aria-label="Live cart summary">
        <h3 style={{ marginBottom: '0.75rem', fontSize: '1.02rem' }}>Live Cart</h3>
        <CartSummaryBox
          compact
          onCheckoutWithGenie={() => void sendMessage('Checkout my cart')}
        />
      </aside>
    </div>
  );
}
