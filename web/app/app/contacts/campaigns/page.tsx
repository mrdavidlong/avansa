import Link from "next/link";
import { PageHeader } from "@/components/ui/page-header";
import { requireAuth } from "@/lib/require-auth";
import { CampaignList } from "./campaign-list";

export default function CampaignsPage() {
  requireAuth();
  return (
    <div>
      <div className="mb-3 text-sm">
        <Link href="/contacts" className="text-slate-500 underline underline-offset-2">
          ← Contacts
        </Link>
      </div>
      <PageHeader
        title="Email campaigns"
        description="One email to a group of your contacts. Replies go to your AI receptionist, which can answer and book."
        action={
          <Link
            href="/contacts/campaigns/new"
            className="rounded-md bg-navy-950 px-3 py-1.5 text-sm font-medium text-white"
          >
            New campaign
          </Link>
        }
      />
      <CampaignList />
    </div>
  );
}
