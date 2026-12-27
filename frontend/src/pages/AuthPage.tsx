import { useState, type FormEvent } from 'react';
import { useAuth } from '../context/AuthContext';
import { ALLERGEN_OPTIONS, DATASET_CITIES, DIET_OPTIONS, formatAllergen } from '../utils/format';
import type { DietInput } from '../types/api';

export function AuthPage() {
  const { login, register, sessionNotice, clearSessionNotice } = useAuth();
  const [mode, setMode] = useState<'login' | 'register'>('login');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [fullName, setFullName] = useState('');
  const [city, setCity] = useState<string>('Bengaluru');
  const [diet, setDiet] = useState<DietInput>('veg');
  const [allergens, setAllergens] = useState<string[]>([]);
  const [budget, setBudget] = useState('');
  const [addressLine, setAddressLine] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [successNotice, setSuccessNotice] = useState<string | null>(null);

  const toggleAllergen = (tag: string) => {
    setAllergens((prev) =>
      prev.includes(tag) ? prev.filter((item) => item !== tag) : [...prev, tag],
    );
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setSuccessNotice(null);
    clearSessionNotice();

    if (!email.trim() || !password) {
      setError('Email and password are required.');
      return;
    }

    if (mode === 'register') {
      if (!fullName.trim()) {
        setError('Please enter your full name.');
        return;
      }
      if (password.length < 8) {
        setError('Password must be at least 8 characters.');
        return;
      }
    }

    setSubmitting(true);
    try {
      if (mode === 'login') {
        await login({ email: email.trim(), password });
      } else {
        const parsedBudget = budget.trim() ? Number(budget.trim()) : null;
        if (parsedBudget !== null && (!Number.isInteger(parsedBudget) || parsedBudget <= 0)) {
          setError('Budget must be a positive whole rupee amount.');
          setSubmitting(false);
          return;
        }
        const registeredEmail = email.trim();
        await register({
          email: registeredEmail,
          password,
          full_name: fullName.trim(),
          city,
          diet,
          allergens,
          budget: parsedBudget,
          address_line: addressLine.trim() || null,
        });
        setMode('login');
        setEmail(registeredEmail);
        setPassword('');
        setFullName('');
        setBudget('');
        setAddressLine('');
        setAllergens([]);
        setSuccessNotice('Account created successfully. Please sign in with your email and password.');
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Authentication failed. Please try again.');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="auth-page">
      <div className="auth-card">
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.65rem' }}>
          <span className="brand-mark" aria-hidden="true">G</span>
          <div>
            <h1 style={{ fontSize: '1.35rem' }}>Twiggy Genie</h1>
            <p className="muted" style={{ margin: 0 }}>
              Safety-enforced AI food ordering assistant
            </p>
          </div>
        </div>

        <div className="auth-tabs" role="tablist" aria-label="Authentication mode">
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'login'}
            className={`auth-tab ${mode === 'login' ? 'active' : ''}`}
            onClick={() => {
              setMode('login');
              setError(null);
            }}
          >
            Sign in
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'register'}
            className={`auth-tab ${mode === 'register' ? 'active' : ''}`}
            onClick={() => {
              setMode('register');
              setError(null);
              setSuccessNotice(null);
            }}
          >
            Create account
          </button>
        </div>

        {sessionNotice && (
          <div className="alert alert-warn" style={{ marginBottom: '0.85rem' }}>
            {sessionNotice}
          </div>
        )}
        {successNotice && (
          <div className="alert alert-success" role="status" style={{ marginBottom: '0.85rem' }}>
            {successNotice}
          </div>
        )}
        {error && (
          <div className="alert alert-error" role="alert" style={{ marginBottom: '0.85rem' }}>
            {error}
          </div>
        )}

        <form className="form-grid" onSubmit={(e) => void handleSubmit(e)}>
          {mode === 'register' && (
            <div className="field">
              <label htmlFor="auth-name">Full name</label>
              <input
                id="auth-name"
                className="input"
                type="text"
                autoComplete="name"
                value={fullName}
                onChange={(e) => setFullName(e.target.value)}
                required
              />
            </div>
          )}

          <div className="field">
            <label htmlFor="auth-email">Email</label>
            <input
              id="auth-email"
              className="input"
              type="email"
              autoComplete="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              required
            />
          </div>

          <div className="field">
            <label htmlFor="auth-password">Password</label>
            <input
              id="auth-password"
              className="input"
              type="password"
              autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              minLength={mode === 'register' ? 8 : 1}
              required
            />
          </div>

          {mode === 'register' && (
            <>
              <div className="form-row-2">
                <div className="field">
                  <label htmlFor="auth-city">City</label>
                  <select
                    id="auth-city"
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
                  <label htmlFor="auth-diet">Diet preference</label>
                  <select
                    id="auth-diet"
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
                <label>Allergens to block (backend-enforced)</label>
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

              <div className="form-row-2">
                <div className="field">
                  <label htmlFor="auth-budget">Default budget (₹, optional)</label>
                  <input
                    id="auth-budget"
                    className="input"
                    type="number"
                    min={1}
                    placeholder="e.g. 500"
                    value={budget}
                    onChange={(e) => setBudget(e.target.value)}
                  />
                </div>
                <div className="field">
                  <label htmlFor="auth-address">Default address (optional)</label>
                  <input
                    id="auth-address"
                    className="input"
                    type="text"
                    placeholder="e.g. Indiranagar"
                    value={addressLine}
                    onChange={(e) => setAddressLine(e.target.value)}
                  />
                </div>
              </div>
            </>
          )}

          <button type="submit" className="btn btn-primary" disabled={submitting}>
            {submitting
              ? mode === 'login'
                ? 'Signing in…'
                : 'Creating account…'
              : mode === 'login'
                ? 'Sign in'
                : 'Create account'}
          </button>
        </form>
      </div>
    </div>
  );
}
