import { useCallback, useEffect, useState } from 'react';
import { apiRequest } from '../api/client';
import type {
  CancelOrderResponse,
  OrderListResponse,
  OrderStatus,
  OrderTrackingResponse,
} from '../types/api';
import { formatDateTime, formatINR } from '../utils/format';

function statusBadgeClass(status: OrderStatus): string {
  if (status === 'DELIVERED') return 'badge-safe';
  if (status === 'CANCELLED') return 'badge-danger';
  if (status === 'OUT_FOR_DELIVERY') return 'badge-info';
  return 'badge-warn';
}

export function OrdersPage() {
  const [data, setData] = useState<OrderListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<OrderTrackingResponse | null>(null);
  const [trackingLoading, setTrackingLoading] = useState(false);
  const [cancelReason, setCancelReason] = useState('');
  const [busyCancel, setBusyCancel] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);

  const loadOrders = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiRequest<OrderListResponse>('/api/orders?limit=30&offset=0');
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load orders.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadOrders();
  }, [loadOrders]);

  const track = async (orderId: string) => {
    setTrackingLoading(true);
    setFeedback(null);
    setError(null);
    try {
      const res = await apiRequest<OrderTrackingResponse>(`/api/orders/${encodeURIComponent(orderId)}/track`);
      setSelected(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load tracking details.');
    } finally {
      setTrackingLoading(false);
    }
  };

  const handleCancel = async (orderId: string) => {
    setBusyCancel(true);
    setFeedback(null);
    setError(null);
    try {
      const res = await apiRequest<CancelOrderResponse>(`/api/orders/${encodeURIComponent(orderId)}/cancel`, {
        method: 'POST',
        body: { reason: cancelReason.trim() || 'Cancelled by user' },
      });
      setCancelReason('');
      setFeedback(`Order ${res.order_number} cancelled (simulated refund initiated).`);
      await track(orderId);
      await loadOrders();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not cancel order.');
    } finally {
      setBusyCancel(false);
    }
  };

  return (
    <div style={{ display: 'grid', gap: '1rem', gridTemplateColumns: selected ? 'minmax(0, 1fr) minmax(300px, 420px)' : '1fr' }}>
      <section className="card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <h2>Order History</h2>
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => void loadOrders()}>
            Refresh
          </button>
        </div>

        {feedback && <div className="alert alert-success" style={{ marginTop: '0.75rem' }}>{feedback}</div>}
        {error && <div className="alert alert-error" style={{ marginTop: '0.75rem' }}>{error}</div>}

        {loading ? (
          <div className="empty-state">Loading orders…</div>
        ) : !data || data.orders.length === 0 ? (
          <div className="empty-state">
            <p style={{ margin: '0 0 0.25rem', fontWeight: 600 }}>No orders yet</p>
            <p className="muted" style={{ margin: 0 }}>
              Orders placed through Genie Chat after explicit confirmation appear here.
            </p>
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.7rem', marginTop: '0.9rem' }}>
            {data.orders.map((order) => (
              <div
                key={order.order_id}
                style={{
                  border: '1px solid var(--border)',
                  borderRadius: '10px',
                  padding: '0.85rem',
                  background: selected?.order_id === order.order_id ? 'var(--accent-soft)' : 'var(--surface)',
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem' }}>
                  <strong>{order.order_number}</strong>
                  <span className={`badge ${statusBadgeClass(order.status)}`}>{order.status}</span>
                </div>
                <div className="muted" style={{ marginTop: '0.2rem' }}>
                  {order.restaurant_name} · {order.item_count} item(s) · {formatINR(order.total_amount)} ·{' '}
                  {formatDateTime(order.placed_at)}
                </div>
                <div style={{ display: 'flex', gap: '0.5rem', marginTop: '0.55rem' }}>
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    onClick={() => void track(order.order_id)}
                  >
                    Track &amp; Details
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {selected && (
        <section className="card" aria-label="Order tracking details">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <h3>{selected.order_number}</h3>
            <div style={{ display: 'flex', gap: '0.4rem' }}>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                disabled={trackingLoading}
                onClick={() => void track(selected.order_id)}
              >
                {trackingLoading ? '…' : 'Refresh status'}
              </button>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => setSelected(null)}>
                Close
              </button>
            </div>
          </div>

          <div style={{ marginTop: '0.5rem', display: 'flex', gap: '0.45rem', flexWrap: 'wrap' }}>
            <span className={`badge ${statusBadgeClass(selected.status)}`}>{selected.status}</span>
            {selected.status !== 'DELIVERED' && selected.status !== 'CANCELLED' && (
              <span className="badge badge-neutral">~{selected.remaining_minutes} min remaining</span>
            )}
          </div>

          <div className="muted" style={{ marginTop: '0.4rem' }}>
            {selected.restaurant_name} ({selected.restaurant_id}) · Placed {formatDateTime(selected.placed_at)}
          </div>

          <div style={{ margin: '0.75rem 0', borderTop: '1px solid var(--border)', paddingTop: '0.5rem' }}>
            {selected.items.map((item) => (
              <div key={item.dish_id} className="summary-row">
                <span>
                  {item.quantity} × {item.name}
                </span>
                <span>{formatINR(item.line_total)}</span>
              </div>
            ))}
            <div className="summary-row">
              <span>Delivery fee</span>
              <span>{formatINR(selected.delivery_fee)}</span>
            </div>
            <div className="summary-row">
              <span>Simulated 5% charge <span className="muted">(not actual GST)</span></span>
              <span>{formatINR(selected.simulated_charge)}</span>
            </div>
            <div className="summary-row total">
              <span>Total</span>
              <span>{formatINR(selected.total_amount)}</span>
            </div>
          </div>

          <h4 style={{ fontSize: '0.9rem' }}>Lifecycle Timeline</h4>
          <ul className="timeline">
            {selected.events.map((ev, idx) => (
              <li key={`${ev.status}-${idx}`} className="timeline-item">
                <span className={`timeline-dot ${ev.status === 'CANCELLED' ? 'cancelled' : ''}`} />
                <div>
                  <strong>{ev.status}</strong>{' '}
                  <span className="muted">· {formatDateTime(ev.created_at)}</span>
                  {ev.note && <div className="muted">{ev.note}</div>}
                </div>
              </li>
            ))}
          </ul>

          {selected.can_cancel && (
            <div style={{ marginTop: '0.95rem', borderTop: '1px solid var(--border)', paddingTop: '0.75rem' }}>
              <label htmlFor="cancel-reason" style={{ fontSize: '0.84rem', fontWeight: 600 }}>
                Cancel reason (optional)
              </label>
              <input
                id="cancel-reason"
                className="input"
                style={{ marginTop: '0.3rem' }}
                placeholder="e.g. Changed my mind"
                value={cancelReason}
                onChange={(e) => setCancelReason(e.target.value)}
              />
              <button
                type="button"
                className="btn btn-danger btn-sm"
                style={{ marginTop: '0.55rem' }}
                disabled={busyCancel}
                onClick={() => void handleCancel(selected.order_id)}
              >
                {busyCancel ? 'Cancelling…' : 'Cancel order'}
              </button>
            </div>
          )}
        </section>
      )}
    </div>
  );
}
