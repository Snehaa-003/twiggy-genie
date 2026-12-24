import { useEffect, useState } from 'react';
import type { PendingCheckoutView } from '../types/api';
import { formatINR, formatRelativeExpiry } from '../utils/format';

interface CheckoutPreviewCardProps {
  preview: PendingCheckoutView;
  disabled: boolean;
  onSendConfirmationMessage: (message: string) => void;
}

/**
 * Displays the safe checkout preview returned by the backend.
 * Intentionally NEVER holds, displays, or fabricates a confirmation ID.
 * Every confirmation step sends a separate explicit chat turn to the backend.
 */
export function CheckoutPreviewCard({
  preview,
  disabled,
  onSendConfirmationMessage,
}: CheckoutPreviewCardProps) {
  const [expiryText, setExpiryText] = useState(() => formatRelativeExpiry(preview.expires_at));
  const isExpired = expiryText === 'Expired';

  useEffect(() => {
    setExpiryText(formatRelativeExpiry(preview.expires_at));
    const timer = window.setInterval(() => {
      setExpiryText(formatRelativeExpiry(preview.expires_at));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [preview.expires_at]);

  const s = preview.preview_summary;
  const items = s.items ?? [];
  const awaitingHighValue = preview.stage === 'awaiting_high_value_ack';

  return (
    <section
      className={`preview-card ${preview.requires_high_value_ack ? 'high-value' : ''}`}
      aria-label="Order checkout preview"
    >
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '0.5rem' }}>
        <h4 style={{ fontSize: '0.96rem' }}>
          {awaitingHighValue ? 'High-Value Acknowledgement Required' : 'Order Preview — Confirmation Needed'}
        </h4>
        <span className={`badge ${isExpired ? 'badge-danger' : 'badge-warn'}`}>
          {isExpired ? 'Expired' : `Expires in ${expiryText}`}
        </span>
      </div>

      {s.restaurant && (
        <div className="muted" style={{ marginTop: '0.3rem' }}>
          <strong>{s.restaurant.name}</strong> ({s.restaurant.id})
          {s.eta_minutes != null ? ` · ETA ~${s.eta_minutes} min` : ''}
        </div>
      )}

      {s.delivery_address && (
        <div className="muted" style={{ marginTop: '0.2rem' }}>
          Deliver to: <strong>{s.delivery_address.label}</strong> — {s.delivery_address.address_line},{' '}
          {s.delivery_address.city}
        </div>
      )}

      {items.length > 0 && (
        <div style={{ margin: '0.65rem 0', borderTop: '1px solid var(--border)', paddingTop: '0.45rem' }}>
          {items.map((item) => (
            <div key={item.dish_id} className="summary-row">
              <span>
                {item.quantity} × {item.name}
              </span>
              <span>{formatINR(item.line_total)}</span>
            </div>
          ))}
        </div>
      )}

      <div style={{ borderTop: '1px solid var(--border)', paddingTop: '0.4rem' }}>
        <div className="summary-row">
          <span>Subtotal</span>
          <span>{formatINR(s.subtotal)}</span>
        </div>
        <div className="summary-row">
          <span>Delivery fee</span>
          <span>{formatINR(s.delivery_fee)}</span>
        </div>
        <div className="summary-row">
          <span>
            Simulated 5% charge{' '}
            <span className="muted" style={{ fontSize: '0.72rem' }}>
              (not actual GST)
            </span>
          </span>
          <span>{formatINR(s.simulated_charge)}</span>
        </div>
        <div className="summary-row total">
          <span>Final total</span>
          <span>{formatINR(preview.total_amount)}</span>
        </div>
      </div>

      {preview.requires_high_value_ack && (
        <div className="alert alert-warn" style={{ marginTop: '0.65rem', fontSize: '0.84rem' }}>
          <strong>Extra confirmation required:</strong>{' '}
          {(s.high_value_reasons ?? []).join(' ') ||
            'This order exceeds ₹2,000 or your saved budget.'}
        </div>
      )}

      {isExpired ? (
        <button
          type="button"
          className="btn btn-secondary btn-sm"
          style={{ marginTop: '0.7rem' }}
          disabled={disabled}
          onClick={() => onSendConfirmationMessage('Checkout my cart again')}
        >
          Request Fresh Preview
        </button>
      ) : awaitingHighValue ? (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.5rem', marginTop: '0.75rem' }}>
          <button
            type="button"
            className="btn btn-primary btn-sm"
            disabled={disabled}
            onClick={() =>
              onSendConfirmationMessage('Yes, I acknowledge the high-value total and confirm my order')
            }
          >
            Acknowledge High-Value Order ({formatINR(preview.total_amount)})
          </button>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            disabled={disabled}
            onClick={() => onSendConfirmationMessage('Cancel checkout, do not place my order')}
          >
            Do not place
          </button>
        </div>
      ) : (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.5rem', marginTop: '0.75rem' }}>
          <button
            type="button"
            className="btn btn-primary btn-sm"
            disabled={disabled}
            onClick={() => onSendConfirmationMessage('Yes, place my order')}
          >
            Confirm &amp; Place Order ({formatINR(preview.total_amount)})
          </button>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            disabled={disabled}
            onClick={() => onSendConfirmationMessage('Cancel checkout, do not place my order')}
          >
            Not now
          </button>
        </div>
      )}

      <p className="muted" style={{ fontSize: '0.75rem', margin: '0.5rem 0 0' }}>
        For your safety, placing an order always requires a separate explicit confirmation turn validated by the backend.
      </p>
    </section>
  );
}
