"use client";

import { useEffect, useState } from "react";
import { Card, CardContent } from "@/components/ui/card";
import { api, type Campaign, type CampaignSettings } from "@/lib/api";
import { formatDateTime } from "../contact-format";

const statusLabel: Record<Campaign["status"], string> = {
  sending: "Sending",
  sent: "Sent",
  paused: "Paused",
};

const statusClass: Record<Campaign["status"], string> = {
  sending: "bg-blue-50 text-blue-700",
  sent: "bg-emerald-50 text-emerald-700",
  paused: "bg-amber-50 text-amber-800",
};

/** The business's campaigns with their counts, and Pause / Resume. Owner only (the API refuses staff). */
export function CampaignList() {
  const [campaigns, setCampaigns] = useState<Campaign[] | null>(null);
  const [settings, setSettings] = useState<CampaignSettings | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function load() {
    try {
      const [list, current] = await Promise.all([api.listCampaigns(), api.getCampaignSettings()]);
      setCampaigns(list);
      setSettings(current);
    } catch (err) {
      const text = err instanceof Error ? err.message : String(err);
      setError(text.startsWith("API 403") ? "Only the business owner can see campaigns." : "Couldn't load campaigns.");
    }
  }

  useEffect(() => {
    void load();
  }, []);

  async function act(campaign: Campaign, action: "pause" | "resume") {
    try {
      await (action === "pause" ? api.pauseCampaign(campaign.id) : api.resumeCampaign(campaign.id));
      await load();
    } catch {
      setError("Couldn't update the campaign. Try again.");
    }
  }

  if (error) return <p className="text-sm text-red-700">{error}</p>;
  if (campaigns === null) return <p className="text-sm text-slate-500">Loading…</p>;

  return (
    <div className="space-y-4">
      {settings && !settings.email_ready ? (
        <p className="rounded-md border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
          Email isn&apos;t set up for your account yet, so campaigns can&apos;t be sent. We&apos;ll let you know when it&apos;s on.
        </p>
      ) : null}
      {settings?.paused_reason ? (
        <p className="rounded-md border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
          Campaigns are paused: {settings.paused_reason}
        </p>
      ) : null}
      {campaigns.length === 0 ? (
        <p className="text-sm text-slate-500">No campaigns yet.</p>
      ) : (
        campaigns.map((campaign) => (
          <Card key={campaign.id}>
            <CardContent className="flex flex-wrap items-start justify-between gap-4 p-5 text-sm">
              <div className="space-y-1">
                <div className="flex items-center gap-2">
                  <span className="font-semibold text-slate-900">{campaign.subject}</span>
                  <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${statusClass[campaign.status]}`}>
                    {statusLabel[campaign.status]}
                  </span>
                </div>
                <div className="text-slate-600">
                  {campaign.sent_count} of {campaign.recipients_count} sent · {campaign.skipped_count} left out ·{" "}
                  {campaign.bounce_count} bounced · {campaign.complaint_count} marked as spam
                </div>
                <div className="text-xs text-slate-500">
                  {formatDateTime(campaign.created_at, null)} by {campaign.created_by_email}
                </div>
                {campaign.paused_reason ? <div className="text-xs text-amber-800">{campaign.paused_reason}</div> : null}
              </div>
              {campaign.status === "sending" ? (
                <button
                  type="button"
                  onClick={() => void act(campaign, "pause")}
                  className="rounded-md border border-slate-200 px-3 py-1.5 font-medium text-slate-700"
                >
                  Pause
                </button>
              ) : campaign.status === "paused" ? (
                <button
                  type="button"
                  onClick={() => void act(campaign, "resume")}
                  className="rounded-md bg-navy-950 px-3 py-1.5 font-medium text-white"
                >
                  Resume
                </button>
              ) : null}
            </CardContent>
          </Card>
        ))
      )}
    </div>
  );
}
