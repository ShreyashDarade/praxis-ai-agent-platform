import { useQuery, useQueryClient } from "@tanstack/react-query";
import { isDesktop } from "@/api/client";
import { createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { credentials, onUnauthorized } from "@/api/client";
import { me as fetchMe } from "@/api/endpoints";
import type { Me } from "@/api/types";

interface AuthState {
  me: Me | undefined;
  loading: boolean;
  signedIn: boolean;
  can: (permission: string) => boolean;
  signIn: (key: string) => Promise<Me>;
  signOut: () => void;
}

const AuthCtx = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  // In the desktop app the in-process core signs every request as the local admin.
  const [hasKey, setHasKey] = useState(() => Boolean(credentials.get()) || isDesktop());

  const meQuery = useQuery({ queryKey: ["me"], queryFn: fetchMe, enabled: hasKey, staleTime: 5 * 60_000, retry: false });

  const signOut = useCallback(() => {
    credentials.clear();
    setHasKey(false);
    qc.clear();
  }, [qc]);

  useEffect(() => onUnauthorized(signOut), [signOut]);

  const signIn = useCallback(async (key: string) => {
    credentials.set(key.trim());
    try {
      const who = await fetchMe();
      qc.setQueryData(["me"], who);
      setHasKey(true);
      return who;
    } catch (err) {
      credentials.clear();
      throw err;
    }
  }, [qc]);

  const value = useMemo<AuthState>(() => {
    const perms = new Set(meQuery.data?.permissions ?? []);
    const system = meQuery.data?.is_system ?? false;
    return {
      me: meQuery.data,
      loading: hasKey && meQuery.isPending,
      signedIn: hasKey && Boolean(meQuery.data),
      can: (p) => system || perms.has(p),
      signIn,
      signOut,
    };
  }, [meQuery.data, meQuery.isPending, hasKey, signIn, signOut]);

  return <AuthCtx.Provider value={value}>{children}</AuthCtx.Provider>;
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthCtx);
  if (!ctx) throw new Error("useAuth outside AuthProvider");
  return ctx;
}
