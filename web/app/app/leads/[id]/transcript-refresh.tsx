"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";

type TranscriptRefreshProps = {
  enabled: boolean;
};

const REFRESH_INTERVAL_MS = 3000;
const MAX_REFRESH_MS = 60000;

export function TranscriptRefresh({ enabled }: TranscriptRefreshProps) {
  const router = useRouter();

  useEffect(() => {
    if (!enabled) return;

    const startedAt = Date.now();
    const intervalId = window.setInterval(() => {
      if (Date.now() - startedAt >= MAX_REFRESH_MS) {
        window.clearInterval(intervalId);
        return;
      }

      router.refresh();
    }, REFRESH_INTERVAL_MS);

    return () => window.clearInterval(intervalId);
  }, [enabled, router]);

  return null;
}
