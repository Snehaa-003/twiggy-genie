import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react';
import { apiRequest } from '../api/client';
import type { AddToCartResult, CartView } from '../types/api';
import { useAuth } from './AuthContext';

interface CartContextValue {
  cart: CartView | null;
  loading: boolean;
  error: string | null;
  isDrawerOpen: boolean;
  openDrawer: () => void;
  closeDrawer: () => void;
  refreshCart: () => Promise<void>;
  addItem: (dishId: string, quantity?: number, replaceCart?: boolean) => Promise<AddToCartResult>;
  updateQuantity: (itemIdOrDishId: string, quantity: number) => Promise<void>;
  removeItem: (itemIdOrDishId: string) => Promise<void>;
  clearCart: () => Promise<void>;
  itemCount: number;
}

const CartContext = createContext<CartContextValue | null>(null);

export function CartProvider({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  const [cart, setCart] = useState<CartView | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [isDrawerOpen, setIsDrawerOpen] = useState(false);

  const refreshCart = useCallback(async () => {
    if (!user) {
      setCart(null);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const data = await apiRequest<CartView>('/api/cart');
      setCart(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load cart.');
    } finally {
      setLoading(false);
    }
  }, [user]);

  useEffect(() => {
    if (user) {
      void refreshCart();
    } else {
      setCart(null);
      setIsDrawerOpen(false);
    }
  }, [user, refreshCart]);

  const addItem = useCallback(
    async (dishId: string, quantity = 1, replaceCart = false): Promise<AddToCartResult> => {
      const result = await apiRequest<AddToCartResult>('/api/cart/items', {
        method: 'POST',
        body: { dish_id: dishId, quantity, replace_cart: replaceCart },
      });
      if (result.cart) {
        setCart(result.cart);
      } else {
        await refreshCart();
      }
      return result;
    },
    [refreshCart],
  );

  const updateQuantity = useCallback(async (itemIdOrDishId: string, quantity: number) => {
    const updated = await apiRequest<CartView>(`/api/cart/items/${encodeURIComponent(itemIdOrDishId)}`, {
      method: 'PATCH',
      body: { quantity },
    });
    setCart(updated);
  }, []);

  const removeItem = useCallback(async (itemIdOrDishId: string) => {
    const updated = await apiRequest<CartView>(`/api/cart/items/${encodeURIComponent(itemIdOrDishId)}`, {
      method: 'DELETE',
    });
    setCart(updated);
  }, []);

  const clearCart = useCallback(async () => {
    const updated = await apiRequest<CartView>('/api/cart', { method: 'DELETE' });
    setCart(updated);
  }, []);

  const itemCount = cart?.items.reduce((sum, item) => sum + item.quantity, 0) ?? 0;

  return (
    <CartContext.Provider
      value={{
        cart,
        loading,
        error,
        isDrawerOpen,
        openDrawer: () => setIsDrawerOpen(true),
        closeDrawer: () => setIsDrawerOpen(false),
        refreshCart,
        addItem,
        updateQuantity,
        removeItem,
        clearCart,
        itemCount,
      }}
    >
      {children}
    </CartContext.Provider>
  );
}

export function useCart(): CartContextValue {
  const ctx = useContext(CartContext);
  if (!ctx) {
    throw new Error('useCart must be used inside CartProvider');
  }
  return ctx;
}
