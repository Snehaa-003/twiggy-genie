import { useAuth } from '../context/AuthContext';
import { useCart } from '../context/CartContext';
import { dietLabel } from '../utils/format';

export type AppTab = 'genie' | 'restaurants' | 'orders' | 'profile';

interface NavbarProps {
  activeTab: AppTab;
  onSelectTab: (tab: AppTab) => void;
}

export function Navbar({ activeTab, onSelectTab }: NavbarProps) {
  const { user, logout } = useAuth();
  const { itemCount, openDrawer } = useCart();

  return (
    <header className="navbar">
      <div className="navbar-inner">
        <button
          type="button"
          className="brand"
          onClick={() => onSelectTab('genie')}
          aria-label="Twiggy Genie Home"
        >
          <span className="brand-mark" aria-hidden="true">G</span>
          <span>Twiggy Genie</span>
        </button>

        <nav className="nav-links" aria-label="Primary navigation">
          {(
            [
              ['genie', 'Genie Chat'],
              ['restaurants', 'Restaurants'],
              ['orders', 'Orders'],
              ['profile', 'Profile'],
            ] as const
          ).map(([tab, label]) => (
            <button
              key={tab}
              type="button"
              className={`nav-btn ${activeTab === tab ? 'active' : ''}`}
              onClick={() => onSelectTab(tab)}
              aria-current={activeTab === tab ? 'page' : undefined}
            >
              {label}
            </button>
          ))}
        </nav>

        <div className="nav-actions">
          {user && (
            <span className="badge badge-safe" title={`City: ${user.city}`}>
              {dietLabel(user.diet)}
            </span>
          )}
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={openDrawer}
            aria-label={`Open cart (${itemCount} items)`}
          >
            Cart {itemCount > 0 ? `(${itemCount})` : ''}
          </button>
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => void logout()}
          >
            Log out
          </button>
        </div>
      </div>
    </header>
  );
}
