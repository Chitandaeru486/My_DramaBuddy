import { create } from "zustand";
import type { User } from "@/lib/types";

const STORAGE_KEY = "dramabuddy_auth_v1";

interface PersistedAuth {
  token: string;
  user: User;
}

interface AuthState {
  token: string | null;
  user: User | null;
  hydrated: boolean;
  setAuth: (token: string, user: User) => void;
  clearAuth: () => void;
  hydrate: () => void;
}

export const useAuthStore = create<AuthState>((set) => ({
  token: null,
  user: null,
  hydrated: false,
  setAuth: (token, user) => {
    if (typeof window !== "undefined") {
      const payload: PersistedAuth = { token, user };
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
    }
    set({ token, user, hydrated: true });
  },
  clearAuth: () => {
    if (typeof window !== "undefined") {
      window.localStorage.removeItem(STORAGE_KEY);
    }
    set({ token: null, user: null, hydrated: true });
  },
  hydrate: () => {
    if (typeof window === "undefined") return;
    try {
      const raw = window.localStorage.getItem(STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw) as PersistedAuth;
        if (parsed?.token && parsed?.user) {
          set({ token: parsed.token, user: parsed.user, hydrated: true });
          return;
        }
      }
    } catch {
      window.localStorage.removeItem(STORAGE_KEY);
    }
    set({ hydrated: true });
  },
}));
