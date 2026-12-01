import Link from "next/link";
import { PageHeader } from "@/components/ui/page-header";
import { requireAuth } from "@/lib/require-auth";
import { ImportFlow } from "./import-flow";

export default function ImportContactsPage() {
  requireAuth();
  return (
    <div>
      <div className="mb-3 text-sm">
        <Link href="/contacts" className="text-slate-500 underline underline-offset-2">
          ← Contacts
        </Link>
      </div>
      <PageHeader
        title="Import contacts"
        description="Bring in your existing customer list from a CSV file (most spreadsheets and CRMs can export one)."
      />
      <ImportFlow />
    </div>
  );
}
