import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from 'react';
import { apiRequest, getApiBaseUrl, getStoredToken, storeToken } from '../api/client';
import { registerSseAuthExpired } from '../api/sse';
import type { LoginRequest, RegisterRequest, TokenResponse, UserProfileView } from '../types/api';

interface AuthContextValue {
  user: UserProfileView | null;
  loading: boolean;
  sessionNotice: string | null;
  clearSessionNotice: () => void;
  login: (payload: LoginRequest) => Promise<void>;
  register: (payload: RegisterRequest) => Promise<void>;
  logout: () => Promise<void>;
  refreshProfile: () => Promise<void>;
  setUser: (user: UserProfileView) => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<UserProfileView | null>(null);
  const [loading, setLoading] = useState<boolean>(() => Boolean(getStoredToken()));
  const [sessionNotice, setSessionNotice] = useState<string | null>(null);

  const handleSessionExpired = useCallback(() => {
    storeToken(null);
    setUser(null);
    setSessionNotice('Your session expired or was revoked. Please sign in again.');
  }, []);

  useEffect(() => {
    registerSseAuthExpired(handleSessionExpired);
    return () => registerSseAuthExpired(null);
  }, [handleSessionExpired]);

  const refreshProfile = useCallback(async () => {
    const profile = await apiRequest<UserProfileView>('/api/profile');
    setUser(profile);
  }, []);

  useEffect(() => {
    const token = getStoredToken();
    if (!token) {
      setLoading(false);
      return;
    }
    refreshProfile()
      .catch(() => {
        storeToken(null);
        setUser(null);
      })
      .finally(() => setLoading(false));
  }, [refreshProfile]);

  const login = useCallback(async (payload: LoginRequest) => {
    setSessionNotice(null);
    const data = await apiRequest<TokenResponse>('/api/auth/login', {
      method: 'POST',
      body: payload,
      auth: false,
    });
    storeToken(data.access_token);
    setUser(data.user);
  }, []);

  const register = useCallback(async (payload: RegisterRequest) => {
    setSessionNotice(null);
    const data = await apiRequest<TokenResponse>('/api/auth/register', {
      method: 'POST',
      body: payload,
      auth: false,
    });
    // Never store the registration JWT or auto-login; best-effort revoke it immediately.
    if (data.access_token) {
      try {
        await fetch(`${getApiBaseUrl()}/api/auth/logout`, {
          method: 'POST',
          headers: { Authorization: `Bearer ${data.access_token}` },
        });
      } catch {
        // Ignore network errors during best-effort revocation of unused token.
      }
    }
  }, []);

  const logout = useCallback(async () => {
    try {
      if (getStoredToken()) {
        await apiRequest('/api/auth/logout', { method: 'POST' });
      }
    } catch {
      // Clear local session even if server-side revocation fails.
    } finally {
      storeToken(null);
      setUser(null);
      setSessionNotice(null);
    }
  }, []);

  return (
    <AuthContext.Provider
      value={{
        user,
        loading,
        sessionNotice,
        clearSessionNotice: () => setSessionNotice(null),
        login,
        register,
        logout,
        refreshProfile,
        setUser,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth must be used inside AuthProvider');
  }
  return ctx;
}
