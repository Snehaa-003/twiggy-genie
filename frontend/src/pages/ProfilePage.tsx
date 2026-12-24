import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { apiRequest } from '../api/client';
import { useAuth } from '../context/AuthContext';
import { useCart } from '../context/CartContext';
import type { AddressView, DietInput } from '../types/api';
import { ALLERGEN_OPTIONS, DATASET_CITIES, DIET_OPTIONS, formatAllergen } from '../utils/format';

export function ProfilePage() {
  const { user, setUser } = useAuth();
  const { refreshCart } = useCart();

  const [fullName, setFullName] = useState(user?.full_name ?? '');
  const [city, setCity] = useState(user?.city ?? 'Bengaluru');
  const [diet, setDiet] = useState<DietInput>(user?.diet ?? 'veg');
  const [allergens, setAllergens] = useState<string[]>(user?.allergens ?? []);
  const [budget, setBudget] = useState(user?.budget != null ? String(user.budget) : '');

  const [addresses, setAddresses] = useState<AddressView[]>([]);
  const [addrLabel, setAddrLabel] = useState('');
  const [addrLine, setAddrLine] = useState('');
  const [addrCity, setAddrCity] = useState(user?.city ?? 'Bengaluru');
  const [addrDefault, setAddrDefault] = useState(true);

  const [saving, setSaving] = useState(false);
  const [addrBusy, setAddrBusy] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const loadAddresses = useCallback(async () => {
    try {
      const data = await apiRequest<AddressView[]>('/api/addresses');
      setAddresses(data);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed to load addresses.');
    }
  }, []);

  useEffect(() => {
    void loadAddresses();
  }, [loadAddresses]);

  useEffect(() => {
    if (!user) return;
    setFullName(user.full_name);
    setCity(user.city);
    setDiet(user.diet);
    setAllergens(user.allergens);
    setBudget(user.budget != null ? String(user.budget) : '');
  }, [user]);

  const toggleAllergen = (tag: string) => {
    setAllergens((prev) =>
      prev.includes(tag) ? prev.filter((a) => a !== tag) : [...prev, tag],
    );
  };

  const handleSaveProfile = async (e: FormEvent) => {
    e.preventDefault();
    setStatusMsg(null);
    setErrorMsg(null);

    const parsedBudget = budget.trim() ? Number(budget.trim()) : null;
    if (parsedBudget !== null && (!Number.isInteger(parsedBudget) || parsedBudget <= 0)) {
      setErrorMsg('Budget must be a positive whole number or left blank.');
      return;
    }

    setSaving(true);
    try {
      const updated = await apiRequest('/api/profile', {
        method: 'PATCH',
        body: {
          full_name: fullName.trim(),
          city,
          diet,
          allergens,
          budget: parsedBudget,
        },
      });
      setUser(updated as typeof user & object);
      await refreshCart();
      setStatusMsg('Profile and safety preferences saved.');
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed to update profile.');
    } finally {
      setSaving(false);
    }
  };

  const handleAddAddress = async (e: FormEvent) => {
    e.preventDefault();
    setStatusMsg(null);
    setErrorMsg(null);
    if (!addrLabel.trim() || addrLine.trim().length < 3) {
      setErrorMsg('Please enter an address label and street line (at least 3 characters).');
      return;
    }
    setAddrBusy(true);
    try {
      await apiRequest<AddressView>('/api/addresses', {
        method: 'POST',
        body: {
          label: addrLabel.trim(),
          address_line: addrLine.trim(),
          city: addrCity,
          is_default: addrDefault,
        },
      });
      setAddrLabel('');
      setAddrLine('');
      await loadAddresses();
      await refreshCart();
      setStatusMsg('Address added.');
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed to add address.');
    } finally {
      setAddrBusy(false);
    }
  };

  const handleSetDefault = async (addressId: string) => {
    setAddrBusy(true);
    setErrorMsg(null);
    try {
      await apiRequest<AddressView>(`/api/addresses/${addressId}`, {
        method: 'PATCH',
        body: { is_default: true },
      });
      await loadAddresses();
      await refreshCart();
      setStatusMsg('Default delivery address updated.');
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Could not update default address.');
    } finally {
      setAddrBusy(false);
    }
  };

  const handleDeleteAddress = async (addressId: string) => {
    setAddrBusy(true);
    setErrorMsg(null);
    try {
      await apiRequest(`/api/addresses/${addressId}`, { method: 'DELETE' });
      await loadAddresses();
      setStatusMsg('Address removed.');
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Could not delete address.');
    } finally {
      setAddrBusy(false);
    }
  };

  return (
    <div style={{ display: 'grid', gap: '1rem', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))' }}>
      <section className="card">
        <h2>Dietary &amp; Safety Profile</h2>
        <p className="muted" style={{ marginTop: '0.25rem' }}>
          All dietary and allergen rules are enforced strictly by the backend across Genie Chat, REST, and MCP.
        </p>

        {statusMsg && (
          <div className="alert alert-success" style={{ marginTop: '0.75rem' }}>
            {statusMsg}
          </div>
        )}
        {errorMsg && (
          <div className="alert alert-error" role="alert" style={{ marginTop: '0.75rem' }}>
            {errorMsg}
          </div>
        )}

        <form className="form-grid" style={{ marginTop: '0.9rem' }} onSubmit={(e) => void handleSaveProfile(e)}>
          <div className="field">
            <label htmlFor="prof-name">Full name</label>
            <input
              id="prof-name"
              className="input"
              value={fullName}
              onChange={(e) => setFullName(e.target.value)}
              required
            />
          </div>

          <div className="form-row-2">
            <div className="field">
              <label htmlFor="prof-city">Default city</label>
              <select
                id="prof-city"
                className="select"
                value={city}
                onChange={(e) => setCity(e.target.value)}
              >
                {DATASET_CITIES.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="prof-diet">Diet</label>
              <select
                id="prof-diet"
                className="select"
                value={diet}
                onChange={(e) => setDiet(e.target.value as DietInput)}
              >
                {DIET_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div className="field">
            <label>Excluded allergens</label>
            <div className="chip-group">
              {ALLERGEN_OPTIONS.map((tag) => {
                const selected = allergens.includes(tag);
                return (
                  <button
                    key={tag}
                    type="button"
                    className={`chip ${selected ? 'selected' : ''}`}
                    aria-pressed={selected}
                    onClick={() => toggleAllergen(tag)}
                  >
                    {formatAllergen(tag)}
                  </button>
                );
              })}
            </div>
          </div>

          <div className="field">
            <label htmlFor="prof-budget">Default per-order budget (₹, optional)</label>
            <input
              id="prof-budget"
              className="input"
              type="number"
              min={1}
              placeholder="Leave blank for no saved budget"
              value={budget}
              onChange={(e) => setBudget(e.target.value)}
            />
          </div>

          <button type="submit" className="btn btn-primary" disabled={saving}>
            {saving ? 'Saving…' : 'Save profile'}
          </button>
        </form>
      </section>

      <section className="card">
        <h2>Saved Delivery Addresses</h2>
        <p className="muted" style={{ marginTop: '0.25rem' }}>
          Orders can only be delivered to a verified address saved on your account.
        </p>

        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.6rem', margin: '0.9rem 0' }}>
          {addresses.length === 0 ? (
            <div className="empty-state">No addresses saved yet.</div>
          ) : (
            addresses.map((addr) => (
              <div
                key={addr.id}
                style={{
                  border: '1px solid var(--border)',
                  borderRadius: '10px',
                  padding: '0.7rem',
                  background: addr.is_default ? 'var(--accent-soft)' : 'var(--surface)',
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <strong>{addr.label}</strong>
                  {addr.is_default && <span className="badge badge-info">Default</span>}
                </div>
                <div className="muted" style={{ marginTop: '0.15rem' }}>
                  {addr.address_line}, {addr.city}
                </div>
                <div style={{ display: 'flex', gap: '0.45rem', marginTop: '0.45rem' }}>
                  {!addr.is_default && (
                    <button
                      type="button"
                      className="btn btn-secondary btn-sm"
                      disabled={addrBusy}
                      onClick={() => void handleSetDefault(addr.id)}
                    >
                      Set default
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn btn-ghost btn-sm"
                    disabled={addrBusy}
                    onClick={() => void handleDeleteAddress(addr.id)}
                  >
                    Delete
                  </button>
                </div>
              </div>
            ))
          )}
        </div>

        <form className="form-grid" onSubmit={(e) => void handleAddAddress(e)}>
          <h3 style={{ fontSize: '0.98rem' }}>Add new address</h3>
          <div className="form-row-2">
            <div className="field">
              <label htmlFor="addr-label">Label</label>
              <input
                id="addr-label"
                className="input"
                placeholder="Home / Office"
                value={addrLabel}
                onChange={(e) => setAddrLabel(e.target.value)}
                required
              />
            </div>
            <div className="field">
              <label htmlFor="addr-city">City</label>
              <select
                id="addr-city"
                className="select"
                value={addrCity}
                onChange={(e) => setAddrCity(e.target.value)}
              >
                {DATASET_CITIES.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </div>
          </div>
          <div className="field">
            <label htmlFor="addr-line">Street / Area</label>
            <input
              id="addr-line"
              className="input"
              placeholder="100 MG Road"
              value={addrLine}
              onChange={(e) => setAddrLine(e.target.value)}
              required
            />
          </div>
          <label style={{ display: 'flex', alignItems: 'center', gap: '0.45rem', fontSize: '0.88rem' }}>
            <input
              type="checkbox"
              checked={addrDefault}
              onChange={(e) => setAddrDefault(e.target.checked)}
            />
            Set as default address
          </label>
          <button type="submit" className="btn btn-secondary" disabled={addrBusy}>
            {addrBusy ? 'Adding…' : 'Add address'}
          </button>
        </form>
      </section>
    </div>
  );
}
