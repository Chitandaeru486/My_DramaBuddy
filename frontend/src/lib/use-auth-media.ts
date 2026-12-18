"use client";

import { useEffect, useState } from "react";
import { API_BASE_URL } from "@/lib/api";
import { useAuthStore } from "@/lib/auth-store";

/**
 * Fetches protected binary media (PNG/MP4/WAV) with Authorization header
 * and exposes a revocable local object URL for <img> / <video> / <audio>.
 */
export function useAuthenticatedMediaUrl(path: string | null): string | null {
  const token = useAuthStore((s) => s.token);
  const [objectUrl, setObjectUrl] = useState<string | null>(null);

  useEffect(() => {
    if (!path || !token) {
      setObjectUrl(null);
      return;
    }

    let revoked = false;
    let createdUrl: string | null = null;
    const controller = new AbortController();

    fetch(`${API_BASE_URL}${path}`, {
      headers: { Authorization: `Bearer ${token}` },
      signal: controller.signal,
    })
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.blob();
      })
      .then((blob) => {
        if (revoked) return;
        createdUrl = URL.createObjectURL(blob);
        setObjectUrl(createdUrl);
      })
      .catch(() => {
        if (!revoked) setObjectUrl(null);
      });

    return () => {
      revoked = true;
      controller.abort();
      if (createdUrl) URL.revokeObjectURL(createdUrl);
    };
  }, [path, token]);

  return objectUrl;
}
