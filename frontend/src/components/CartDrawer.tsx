import { useEffect } from 'react';
import { useCart } from '../context/CartContext';
import { CartSummaryBox } from './CartSummaryBox';

interface CartDrawerProps {
  onCheckoutWithGenie: () => void;
}

export function CartDrawer({ onCheckoutWithGenie }: CartDrawerProps) {
  const { isDrawerOpen, closeDrawer } = useCart();

  useEffect(() => {
    if (!isDrawerOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') closeDrawer();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [isDrawerOpen, closeDrawer]);

  if (!isDrawerOpen) return null;

  return (
    <div
      className="drawer-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Shopping cart"
      onClick={(e) => {
        if (e.target === e.currentTarget) closeDrawer();
      }}
    >
      <div className="drawer-panel">
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            marginBottom: '1rem',
          }}
        >
          <h2>Live Cart</h2>
          <button type="button" className="btn btn-ghost btn-sm" onClick={closeDrawer}>
            Close
          </button>
        </div>
        <CartSummaryBox
          onCheckoutWithGenie={() => {
            closeDrawer();
            onCheckoutWithGenie();
          }}
        />
      </div>
    </div>
  );
}
