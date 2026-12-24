import { useCallback, useEffect, useState } from 'react';
import { ApiError, apiRequest } from '../api/client';
import { useAuth } from '../context/AuthContext';
import { useCart } from '../context/CartContext';
import type {
  DishSummary,
  GetMenuResponse,
  RestaurantSummary,
  SearchRestaurantsResponse,
} from '../types/api';
import {
  CUISINES,
  DATASET_CITIES,
  dietLabel,
  formatAllergen,
  formatBlockedReason,
  formatINR,
  formatPriceBand,
} from '../utils/format';

export function RestaurantsPage() {
  const { user } = useAuth();
  const { addItem, openDrawer } = useCart();

  const [city, setCity] = useState(user?.city ?? 'Bengaluru');
  const [cuisine, setCuisine] = useState('');
  const [query, setQuery] = useState('');
  const [maxPrice, setMaxPrice] = useState('');
  const [minRating, setMinRating] = useState('');
  const [openOnly, setOpenOnly] = useState(false);
  const [vegOnly, setVegOnly] = useState(false);
  const [jainOnly, setJainOnly] = useState(false);

  const [results, setResults] = useState<SearchRestaurantsResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [selectedRest, setSelectedRest] = useState<RestaurantSummary | null>(null);
  const [menu, setMenu] = useState<GetMenuResponse | null>(null);
  const [menuLoading, setMenuLoading] = useState(false);
  const [menuError, setMenuError] = useState<string | null>(null);

  const [cartNotice, setCartNotice] = useState<string | null>(null);
  const [cartAlternatives, setCartAlternatives] = useState<DishSummary[]>([]);
  const [addingDishId, setAddingDishId] = useState<string | null>(null);

  const search = useCallback(async () => {
    setLoading(true);
    setError(null);
    const params = new URLSearchParams();
    params.set('city', city);
    if (cuisine) params.set('cuisine', cuisine);
    if (query.trim()) params.set('query', query.trim());
    if (maxPrice.trim()) params.set('max_price', maxPrice.trim());
    if (minRating.trim()) params.set('min_rating', minRating.trim());
    params.set('open_only', String(openOnly));
    if (vegOnly) params.set('veg_only', 'true');
    if (jainOnly) params.set('jain_only', 'true');
    params.set('limit', '30');

    try {
      const data = await apiRequest<SearchRestaurantsResponse>(`/api/restaurants?${params.toString()}`);
      setResults(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load restaurants.');
    } finally {
      setLoading(false);
    }
  }, [city, cuisine, query, maxPrice, minRating, openOnly, vegOnly, jainOnly]);

  useEffect(() => {
    void search();
  }, [search]);

  const openMenu = async (rest: RestaurantSummary) => {
    setSelectedRest(rest);
    setMenu(null);
    setMenuLoading(true);
    setMenuError(null);
    setCartNotice(null);
    setCartAlternatives([]);
    try {
      const data = await apiRequest<GetMenuResponse>(
        `/api/restaurants/${encodeURIComponent(rest.id)}/menu?include_blocked=true&limit=50`,
      );
      setMenu(data);
    } catch (err) {
      setMenuError(err instanceof Error ? err.message : 'Failed to load menu.');
    } finally {
      setMenuLoading(false);
    }
  };

  const handleAddDish = async (dishId: string, replaceCart = false) => {
    setAddingDishId(dishId);
    setCartNotice(null);
    setCartAlternatives([]);
    try {
      await addItem(dishId, 1, replaceCart);
      setCartNotice(`Added ${dishId} to your cart.`);
      openDrawer();
    } catch (err) {
      if (err instanceof ApiError) {
        const alts = (err.details.safe_alternatives as DishSummary[] | undefined) ?? [];
        setCartAlternatives(alts);
        if (err.code === 'DIFFERENT_RESTAURANT') {
          setCartNotice(`${err.message}`);
          if (window.confirm('Replace your existing cart with this restaurant?')) {
            await handleAddDish(dishId, true);
            return;
          }
        } else {
          setCartNotice(err.message);
        }
      } else {
        setCartNotice(err instanceof Error ? err.message : 'Could not add dish.');
      }
    } finally {
      setAddingDishId(null);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '1rem' }}>
      <section className="card">
        <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: '0.5rem' }}>
          <div>
            <h2>Explore Restaurants</h2>
            <p className="muted" style={{ margin: '0.2rem 0 0' }}>
              Safety filters automatically apply your profile ({user ? dietLabel(user.diet) : ''}
              {user?.allergens.length ? `, excluding ${user.allergens.map(formatAllergen).join(', ')}` : ''}).
            </p>
          </div>
          {results && <span className="badge badge-neutral">{results.total_matches} matches</span>}
        </div>

        <div className="filters-bar" style={{ marginTop: '0.9rem' }}>
          <div className="field">
            <label htmlFor="f-city">City</label>
            <select id="f-city" className="select" value={city} onChange={(e) => setCity(e.target.value)}>
              {DATASET_CITIES.map((c) => (
                <option key={c} value={c}>{c}</option>
              ))}
            </select>
          </div>
          <div className="field">
            <label htmlFor="f-cuisine">Cuisine</label>
            <select id="f-cuisine" className="select" value={cuisine} onChange={(e) => setCuisine(e.target.value)}>
              <option value="">All cuisines</option>
              {CUISINES.map((c) => (
                <option key={c} value={c}>{c}</option>
              ))}
            </select>
          </div>
          <div className="field">
            <label htmlFor="f-query">Search</label>
            <input
              id="f-query"
              className="input"
              placeholder="Dish or restaurant"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="f-price">Max dish price (₹)</label>
            <input
              id="f-price"
              className="input"
              type="number"
              min={1}
              placeholder="e.g. 300"
              value={maxPrice}
              onChange={(e) => setMaxPrice(e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="f-rating">Min rating</label>
            <input
              id="f-rating"
              className="input"
              type="number"
              step="0.1"
              min={0}
              max={5}
              placeholder="e.g. 4.0"
              value={minRating}
              onChange={(e) => setMinRating(e.target.value)}
            />
          </div>
        </div>

        <div className="chip-group">
          <button
            type="button"
            className={`chip ${openOnly ? 'selected' : ''}`}
            aria-pressed={openOnly}
            onClick={() => setOpenOnly((v) => !v)}
          >
            Open only
          </button>
          <button
            type="button"
            className={`chip ${vegOnly ? 'selected' : ''}`}
            aria-pressed={vegOnly}
            onClick={() => setVegOnly((v) => !v)}
          >
            Veg only
          </button>
          <button
            type="button"
            className={`chip ${jainOnly ? 'selected' : ''}`}
            aria-pressed={jainOnly}
            onClick={() => setJainOnly((v) => !v)}
          >
            Jain-friendly
          </button>
        </div>
      </section>

      {error && <div className="alert alert-error">{error}</div>}
      {results?.fallback_notice && <div className="alert alert-info">{results.fallback_notice}</div>}

      {selectedRest && (
        <section className="card" aria-label={`Menu for ${selectedRest.name}`}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '0.75rem' }}>
            <div>
              <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
                <h2>{selectedRest.name}</h2>
                <span className="badge badge-neutral">{selectedRest.id}</span>
                {selectedRest.can_order_now ? (
                  <span className="badge badge-safe">Open</span>
                ) : (
                  <span className="badge badge-danger">Closed</span>
                )}
              </div>
              <div className="muted" style={{ marginTop: '0.2rem' }}>
                {selectedRest.cuisine} · {selectedRest.city} · ⭐ {selectedRest.rating} ·{' '}
                {formatPriceBand(selectedRest.price_band)} · {selectedRest.open_hours}
                {selectedRest.estimated_travel_minutes != null
                  ? ` · ~${selectedRest.estimated_travel_minutes} min travel`
                  : ''}
              </div>
              <div className="vendor-note" title={selectedRest.vendor_description.warning}>
                <strong>Third-party description (untrusted data):</strong>{' '}
                {selectedRest.vendor_description.text}
              </div>
            </div>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => {
                setSelectedRest(null);
                setMenu(null);
              }}
            >
              Close menu
            </button>
          </div>

          {!selectedRest.can_order_now && (
            <div className="alert alert-error" style={{ marginTop: '0.75rem' }}>
              {selectedRest.closed_reason || 'This restaurant is currently closed and cannot accept orders.'}
            </div>
          )}

          {cartNotice && (
            <div className="alert alert-warn" style={{ marginTop: '0.75rem' }}>
              {cartNotice}
              {cartAlternatives.length > 0 && (
                <div style={{ marginTop: '0.4rem' }}>
                  <strong>Safe alternatives:</strong>{' '}
                  {cartAlternatives.map((a) => `${a.name} (${a.id}, ${formatINR(a.price)})`).join(', ')}
                </div>
              )}
            </div>
          )}

          {menuError && <div className="alert alert-error" style={{ marginTop: '0.75rem' }}>{menuError}</div>}

          {menuLoading ? (
            <div className="empty-state">Loading menu…</div>
          ) : menu ? (
            <>
              <div style={{ display: 'flex', gap: '0.5rem', margin: '0.85rem 0 0.65rem', flexWrap: 'wrap' }}>
                <span className="badge badge-safe">{menu.safe_count} safe for you</span>
                <span className="badge badge-danger">{menu.blocked_count} restricted</span>
              </div>
              <div className="dish-list">
                {menu.dishes.map((dish) => {
                  const canAdd = selectedRest.can_order_now && dish.is_safe_for_user;
                  return (
                    <div
                      key={dish.id}
                      className={`dish-row ${!dish.is_safe_for_user ? 'unsafe' : ''}`}
                    >
                      <div style={{ flex: 1 }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '0.4rem', flexWrap: 'wrap' }}>
                          <strong>{dish.name}</strong>
                          <span className="muted" style={{ fontSize: '0.76rem' }}>{dish.id}</span>
                          <span
                            className={`badge ${
                              dish.veg_type === 'veg'
                                ? 'badge-safe'
                                : dish.veg_type === 'egg'
                                  ? 'badge-warn'
                                  : 'badge-danger'
                            }`}
                          >
                            {dish.veg_type}
                          </span>
                          {dish.jain_friendly && <span className="badge badge-info">Jain</span>}
                        </div>
                        <div className="muted" style={{ marginTop: '0.2rem' }}>
                          {formatINR(dish.price)} · ⭐ {dish.rating} · Spice {dish.spice_level}/5 · {dish.prep_minutes} min prep
                          {dish.allergens.length > 0
                            ? ` · Allergens: ${dish.allergens.map(formatAllergen).join(', ')}`
                            : ' · No listed allergens'}
                        </div>
                        {!dish.is_safe_for_user && dish.blocked_reasons.length > 0 && (
                          <div className="badge badge-danger" style={{ marginTop: '0.35rem' }}>
                            Blocked: {dish.blocked_reasons.map(formatBlockedReason).join(', ')}
                          </div>
                        )}
                      </div>
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        disabled={!canAdd || addingDishId === dish.id}
                        onClick={() => void handleAddDish(dish.id)}
                      >
                        {addingDishId === dish.id
                          ? 'Adding…'
                          : !selectedRest.can_order_now
                            ? 'Closed'
                            : !dish.is_safe_for_user
                              ? 'Unsafe'
                              : 'Add'}
                      </button>
                    </div>
                  );
                })}
              </div>
            </>
          ) : null}
        </section>
      )}

      {loading ? (
        <div className="card empty-state">Searching restaurants…</div>
      ) : results && results.restaurants.length > 0 ? (
        <div className="rest-grid">
          {results.restaurants.map((rest) => (
            <article key={rest.id} className="card" style={{ display: 'flex', flexDirection: 'column', gap: '0.45rem' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '0.5rem' }}>
                <div>
                  <h3 style={{ fontSize: '1.02rem' }}>{rest.name}</h3>
                  <div className="muted">{rest.cuisine} · {rest.id}</div>
                </div>
                <span className={`badge ${rest.can_order_now ? 'badge-safe' : 'badge-danger'}`}>
                  {rest.can_order_now ? 'Open' : 'Closed'}
                </span>
              </div>
              <div className="muted">
                ⭐ {rest.rating} · {formatPriceBand(rest.price_band)} · {rest.open_hours}
                {rest.estimated_travel_minutes != null ? ` · ~${rest.estimated_travel_minutes} min` : ''}
              </div>
              {rest.matching_safe_dish_count != null && (
                <div style={{ fontSize: '0.84rem', color: 'var(--safe)', fontWeight: 600 }}>
                  {rest.matching_safe_dish_count} safe matching dishes
                </div>
              )}
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                style={{ marginTop: 'auto', alignSelf: 'flex-start' }}
                onClick={() => void openMenu(rest)}
              >
                View menu
              </button>
            </article>
          ))}
        </div>
      ) : null}
    </div>
  );
}
