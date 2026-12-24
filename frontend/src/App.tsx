import { useState } from 'react';
import { CartDrawer } from './components/CartDrawer';
import { Navbar, type AppTab } from './components/Navbar';
import { AuthProvider, useAuth } from './context/AuthContext';
import { CartProvider } from './context/CartContext';
import { AuthPage } from './pages/AuthPage';
import { GeniePage } from './pages/GeniePage';
import { OrdersPage } from './pages/OrdersPage';
import { ProfilePage } from './pages/ProfilePage';
import { RestaurantsPage } from './pages/RestaurantsPage';

function AppShell() {
  const { user, loading } = useAuth();
  const [activeTab, setActiveTab] = useState<AppTab>('genie');
  const [queuedPrompt, setQueuedPrompt] = useState<string | null>(null);

  if (loading) {
    return (
      <div className="auth-page">
        <div className="card empty-state" style={{ maxWidth: '320px' }}>
          Restoring your Twiggy Genie session…
        </div>
      </div>
    );
  }

  if (!user) {
    return <AuthPage />;
  }

  const handleCheckoutWithGenie = () => {
    setActiveTab('genie');
    setQueuedPrompt('Checkout my cart');
  };

  return (
    <div className="app-shell">
      <Navbar activeTab={activeTab} onSelectTab={setActiveTab} />
      <main className="main-content">
        {activeTab === 'genie' && (
          <GeniePage
            queuedPrompt={queuedPrompt}
            onQueuedPromptConsumed={() => setQueuedPrompt(null)}
            onGoToOrders={() => setActiveTab('orders')}
          />
        )}
        {activeTab === 'restaurants' && <RestaurantsPage />}
        {activeTab === 'orders' && <OrdersPage />}
        {activeTab === 'profile' && <ProfilePage />}
      </main>
      <CartDrawer onCheckoutWithGenie={handleCheckoutWithGenie} />
    </div>
  );
}

export function App() {
  return (
    <AuthProvider>
      <CartProvider>
        <AppShell />
      </CartProvider>
    </AuthProvider>
  );
}
