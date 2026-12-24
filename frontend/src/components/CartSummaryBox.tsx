import { useState } from 'react';
import { useCart } from '../context/CartContext';
import { formatAllergen, formatBlockedReason, formatINR } from '../utils/format';

interface CartSummaryBoxProps {
  onCheckoutWithGenie: () => void;
  compact?: boolean;
}

export function CartSummaryBox({ onCheckoutWithGenie, compact = false }: CartSummaryBoxProps) {
  const { cart, loading, error, updateQuantity, removeItem, clearCart } = useCart();
  const [busyId, setBusyId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const handleQty = async (targetId: string, nextQty: number) => {
    setBusyId(targetId);
    setActionError(null);
    try {
      await updateQuantity(targetId, nextQty);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Failed to update quantity.');
    } finally {
      setBusyId(null);
    }
  };

  const handleRemove = async (targetId: string) => {
    setBusyId(targetId);
    setActionError(null);
    try {
      await removeItem(targetId);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Failed to remove item.');
    } finally {
      setBusyId(null);
    }
  };

  const handleClear = async () => {
    setBusyId('__clear__');
    setActionError(null);
    try {
      await clearCart();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Failed to clear cart.');
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div>
      {error && <div className="alert alert-error" style={{ marginBottom: '0.6rem' }}>{error}</div>}
      {actionError && (
        <div className="alert alert-error" style={{ marginBottom: '0.6rem' }}>
          {actionError}
        </div>
      )}

      {loading && !cart ? (
        <div className="empty-state">Loading cart…</div>
      ) : !cart || cart.is_empty ? (
        <div className="empty-state">
          <p style={{ margin: '0 0 0.25rem', fontWeight: 600 }}>Your cart is empty</p>
          <p className="muted" style={{ margin: 0 }}>
            Ask Genie for safe dishes or browse Restaurants.
          </p>
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}>
          {cart.restaurant && (
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <div>
                <div style={{ fontWeight: 700, fontSize: compact ? '0.9rem' : '0.98rem' }}>
                  {cart.restaurant.name}
                </div>
                <div className="muted">
                  {cart.restaurant.id} · {cart.restaurant.cuisine}
                  {cart.estimated_eta_minutes != null ? ` · ~${cart.estimated_eta_minutes} min` : ''}
                </div>
              </div>
              {!cart.restaurant.can_order_now && (
                <span className="badge badge-danger">Closed</span>
              )}
            </div>
          )}

          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.55rem' }}>
            {cart.items.map((item) => {
              const targetId = item.id || item.dish_id;
              const isBusy = busyId === targetId;
              return (
                <div
                  key={item.dish_id}
                  style={{
                    border: '1px solid var(--border)',
                    borderRadius: '10px',
                    padding: '0.6rem',
                    background: item.is_safe_for_user ? 'var(--surface)' : 'var(--danger-soft)',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', gap: '0.5rem' }}>
                    <div style={{ fontWeight: 600, fontSize: '0.88rem' }}>{item.name}</div>
                    <div style={{ fontWeight: 700, fontSize: '0.88rem' }}>
                      {formatINR(item.line_total)}
                    </div>
                  </div>
                  <div className="muted" style={{ fontSize: '0.78rem', marginTop: '0.15rem' }}>
                    {item.dish_id} · {formatINR(item.unit_price)} each
                    {item.allergens.length > 0
                      ? ` · ${item.allergens.map(formatAllergen).join(', ')}`
                      : ''}
                  </div>
                  {!item.is_safe_for_user && item.blocked_reasons.length > 0 && (
                    <div className="badge badge-danger" style={{ marginTop: '0.3rem' }}>
                      {item.blocked_reasons.map(formatBlockedReason).join('; ')}
                    </div>
                  )}
                  <div
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'space-between',
                      marginTop: '0.45rem',
                    }}
                  >
                    <div style={{ display: 'inline-flex', alignItems: 'center', gap: '0.35rem' }}>
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        disabled={isBusy}
                        aria-label={`Decrease quantity of ${item.name}`}
                        onClick={() => void handleQty(targetId, item.quantity - 1)}
                      >
                        −
                      </button>
                      <span style={{ minWidth: '1.4rem', textAlign: 'center', fontWeight: 700 }}>
                        {item.quantity}
                      </span>
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        disabled={isBusy || item.quantity >= 50}
                        aria-label={`Increase quantity of ${item.name}`}
                        onClick={() => void handleQty(targetId, item.quantity + 1)}
                      >
                        +
                      </button>
                    </div>
                    <button
                      type="button"
                      className="btn btn-ghost btn-sm"
                      disabled={isBusy}
                      onClick={() => void handleRemove(targetId)}
                    >
                      Remove
                    </button>
                  </div>
                </div>
              );
            })}
          </div>

          {cart.warnings.length > 0 && (
            <div className="alert alert-warn" style={{ fontSize: '0.82rem' }}>
              {cart.warnings.map((w, idx) => (
                <div key={idx}>{w}</div>
              ))}
            </div>
          )}

          <div style={{ borderTop: '1px solid var(--border)', paddingTop: '0.6rem' }}>
            <div className="summary-row">
              <span>Subtotal</span>
              <span>{formatINR(cart.subtotal)}</span>
            </div>
            <div className="summary-row">
              <span>Delivery fee</span>
              <span>{formatINR(cart.delivery_fee)}</span>
            </div>
            <div className="summary-row">
              <span>
                Simulated 5% charge{' '}
                <span className="muted" style={{ fontSize: '0.72rem' }}>
                  (not actual GST)
                </span>
              </span>
              <span>{formatINR(cart.simulated_charge)}</span>
            </div>
            <div className="summary-row total">
              <span>Total</span>
              <span>{formatINR(cart.total_amount)}</span>
            </div>
            {cart.estimated_eta_minutes != null && (
              <div className="muted" style={{ marginTop: '0.2rem', textAlign: 'right' }}>
                Estimated delivery: ~{cart.estimated_eta_minutes} min
              </div>
            )}
          </div>

          <button
            type="button"
            className="btn btn-primary"
            onClick={onCheckoutWithGenie}
            disabled={loading}
          >
            Review &amp; Checkout with Genie
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            disabled={busyId === '__clear__'}
            onClick={() => void handleClear()}
          >
            Clear cart
          </button>
        </div>
      )}
    </div>
  );
}
