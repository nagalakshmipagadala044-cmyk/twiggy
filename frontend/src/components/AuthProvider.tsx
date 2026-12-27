"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { useRouter } from "next/navigation";
import { getMe, setUnauthorizedHandler } from "@/lib/api";
import { clearStoredToken, getStoredToken, setStoredToken } from "@/lib/storage";
import type { UserResponse } from "@/lib/types";

interface AuthContextValue {
  token: string | null;
  user: UserResponse | null;
  ready: boolean;
  authError: string | null;
  loginWithToken: (newToken: string, knownUser?: UserResponse | null) => Promise<void>;
  logout: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const router = useRouter();
  const [token, setToken] = useState<string | null>(null);
  const [user, setUser] = useState<UserResponse | null>(null);
  const [ready, setReady] = useState(false);
  const [authError, setAuthError] = useState<string | null>(null);

  const logout = useCallback(() => {
    clearStoredToken();
    setToken(null);
    setUser(null);
    setAuthError(null);
    router.replace("/login");
  }, [router]);

  useEffect(() => {
    setUnauthorizedHandler(() => {
      clearStoredToken();
      setToken(null);
      setUser(null);
      router.replace("/login");
    });
    return () => {
      setUnauthorizedHandler(null);
    };
  }, [router]);

  useEffect(() => {
    let active = true;
    const stored = getStoredToken();

    async function hydrate() {
      if (!stored) {
        if (active) {
          setReady(true);
        }
        return;
      }
      setToken(stored);
      try {
        const me = await getMe(stored);
        if (!active) return;
        setUser(me);
        setAuthError(null);
      } catch (err) {
        if (!active) return;
        const message = err instanceof Error ? err.message : "Could not verify session.";
        setAuthError(message);
      } finally {
        if (active) {
          setReady(true);
        }
      }
    }

    void hydrate();
    return () => {
      active = false;
    };
  }, []);

  const loginWithToken = useCallback(
    async (newToken: string, knownUser: UserResponse | null = null) => {
      setStoredToken(newToken);
      setToken(newToken);
      setAuthError(null);
      if (knownUser) {
        setUser(knownUser);
        return;
      }
      try {
        const me = await getMe(newToken);
        setUser(me);
      } catch {
        setUser(null);
      }
    },
    []
  );

  const value = useMemo<AuthContextValue>(
    () => ({ token, user, ready, authError, loginWithToken, logout }),
    [token, user, ready, authError, loginWithToken, logout]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error("useAuth must be used inside AuthProvider");
  }
  return ctx;
}
