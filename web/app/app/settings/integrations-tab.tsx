"use client";

import { useEffect, useState } from "react";
import { api, type Integration } from "@/lib/api";
import { Card, CardContent, CardHeader } from "@/components/ui/card";

export function IntegrationsTab({ live }: { live: boolean }) {
  const [integrations, setIntegrations] = useState<Integration[]>([]);
  const [loading, setLoading] = useState(true);
  const [connecting, setConnecting] = useState(false);
  const [disconnecting, setDisconnecting] = useState(false);
  const [showDisconnectConfirm, setShowDisconnectConfirm] = useState(false);
  const [toast, setToast] = useState<string | null>(null);

  const googleIntegration = integrations.find((i) => i.provider === "google_calendar");

  useEffect(() => {
    if (!live) { setLoading(false); return; }
    api.listIntegrations()
      .then(setIntegrations)
      .catch(() => {})
      .finally(() => setLoading(false));
  }, [live]);

  // Show success toast when redirected back after OAuth
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get("connected") === "1") {
      setToast("Google Calendar connected. New bookings will sync automatically.");
      // Clean URL without reloading
      const url = new URL(window.location.href);
      url.searchParams.delete("connected");
      window.history.replaceState({}, "", url.toString());
      // Refresh integrations list
      api.listIntegrations().then(setIntegrations).catch(() => {});
    }
  }, []);

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), 5000);
    return () => clearTimeout(t);
  }, [toast]);

  async function handleConnect() {
    setConnecting(true);
    try {
      const { url } = await api.getGoogleAuthUrl();
      window.location.href = url;
    } catch {
      setConnecting(false);
    }
  }

  async function handleDisconnect() {
    setDisconnecting(true);
    try {
      await api.disconnectGoogle();
      setIntegrations((prev) => prev.filter((i) => i.provider !== "google_calendar"));
      setShowDisconnectConfirm(false);
      setToast("Google Calendar disconnected.");
    } catch {
      // ignore
    } finally {
      setDisconnecting(false);
    }
  }

  return (
    <div className="space-y-4">
      {toast && (
        <div className="rounded-md border border-emerald-200 bg-emerald-50 px-4 py-2 text-xs text-emerald-700">
          {toast}
        </div>
      )}

      <Card>
        <CardHeader>
          <h2 className="text-base font-semibold text-slate-900">Integrations</h2>
        </CardHeader>
        <CardContent>
          <div className="divide-y divide-slate-100">
            {/* Google Calendar */}
            <div className="py-5 first:pt-0 last:pb-0">
              <div className="flex items-start justify-between gap-6">
                <div className="flex-1">
                  <div className="flex items-center gap-2">
                    <p className="text-sm font-semibold text-slate-800">Google Calendar</p>
                    {googleIntegration && (
                      <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-semibold uppercase text-emerald-700">
                        Connected
                      </span>
                    )}
                  </div>
                  <p className="mt-1 text-xs text-slate-500">
                    Sync new bookings directly to your Google Calendar.
                  </p>

                  {googleIntegration ? (
                    <p className="mt-2 text-xs text-slate-400">
                      Syncing to{" "}
                      <span className="font-medium text-slate-600">
                        {googleIntegration.calendar_id ?? "Primary Calendar"}
                      </span>
                      . Bookings created before connecting are stored in Avansa only.
                    </p>
                  ) : (
                    !loading && (
                      <p className="mt-2 text-xs text-slate-400">
                        Only new bookings will sync after you connect.
                        Existing bookings won&apos;t be exported to Google Calendar.
                      </p>
                    )
                  )}
                </div>

                <div className="shrink-0">
                  {loading ? (
                    <span className="text-xs text-slate-400">Loading…</span>
                  ) : googleIntegration ? (
                    <button
                      onClick={() => setShowDisconnectConfirm(true)}
                      disabled={!live}
                      className="rounded-md border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-40"
                    >
                      Disconnect
                    </button>
                  ) : (
                    <button
                      onClick={handleConnect}
                      disabled={!live || connecting}
                      className="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-700 disabled:opacity-40"
                    >
                      {connecting ? "Redirecting…" : "Connect Google Calendar"}
                    </button>
                  )}
                </div>
              </div>
            </div>
          </div>
        </CardContent>
      </Card>

      {/* Disconnect confirmation dialog */}
      {showDisconnectConfirm && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30">
          <div className="mx-4 w-full max-w-md rounded-xl bg-white p-6 shadow-xl">
            <h3 className="text-base font-semibold text-slate-900">Disconnect Google Calendar?</h3>
            <div className="mt-3 space-y-2 text-sm text-slate-600">
              <p>
                Future bookings will no longer sync to Google Calendar and will be
                managed by Avansa only.
              </p>
              <p>
                Your existing Google Calendar events will remain in your calendar
                but won&apos;t be updated if bookings change.
              </p>
              <p>
                Upcoming bookings already synced to Google will continue to appear
                in Avansa — they just won&apos;t stay in sync.
              </p>
            </div>
            <div className="mt-5 flex justify-end gap-3">
              <button
                onClick={() => setShowDisconnectConfirm(false)}
                className="rounded-md border border-slate-200 px-4 py-2 text-sm font-medium text-slate-600 hover:bg-slate-50"
              >
                Cancel
              </button>
              <button
                onClick={handleDisconnect}
                disabled={disconnecting}
                className="rounded-md bg-rose-600 px-4 py-2 text-sm font-medium text-white hover:bg-rose-700 disabled:opacity-50"
              >
                {disconnecting ? "Disconnecting…" : "Disconnect"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
