/**
 * API client.
 *
 * Use `api` (exported below) for client components.
 * Use `serverApi()` from lib/server-api.ts for server components — it injects
 * the X-Avansa-Acting-Business-Id cookie and Supabase session JWT so business
 * switching and authenticated requests both work.
 *
 * Auth model:
 *   - Browser: we read the Supabase session via `supabaseBrowser()` and attach
 *     `Authorization: Bearer <jwt>` on every request.
 *   - Server: `serverApi()` reads the session cookie and passes the JWT in via
 *     `extraHeaders`, since `supabaseBrowser()` is not callable on the server.
 *   - When Supabase isn't configured (local dev), no Authorization header is
 *     sent, and the backend's dev fallback (api/app/core/auth.py) takes over.
 */

import {
  supabaseBrowser,
  isSupabaseConfigured,
  ACTING_BUSINESS_COOKIE,
} from "./supabase";

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";

async function browserAuthHeader(): Promise<Record<string, string>> {
  if (typeof window === "undefined") return {};
  if (!isSupabaseConfigured()) return {};
  const supabase = supabaseBrowser();
  const {
    data: { session },
  } = await supabase.auth.getSession();
  const token = session?.access_token;
  return token ? { Authorization: `Bearer ${token}` } : {};
}

// ── Types (mirror api/app/schemas) ──────────────────────────────────────────

export interface Business {
  id: string;
  name: string;
  timezone: string;
  vertical: string;
  business_phone: string | null;
  plan: string;
  settings_json: Record<string, unknown>;
}

export interface ServiceCatalogItem {
  id: string;
  business_id: string;
  name: string;
  duration_min: number;
  price_range_min: number | null;
  price_range_max: number | null;
  // What the price covers when it isn't the whole cost; the AI says it with the price.
  price_note: string | null;
  intake_schema_json: Record<string, unknown>;
  // Skill tags a staff member needs to be booked for this service; [] = anyone.
  required_skills_json: string[];
}

export interface ProviderAvailability {
  id: string;
  provider_id: string;
  weekday: number;
  start_time: string; // "HH:MM:SS" from API
  end_time: string;
}

export interface Provider {
  id: string;
  business_id: string;
  name: string;
  // Skill tags this staff member performs, e.g. ["dry_eye"].
  skills: string[];
  availability: ProviderAvailability[];
}

export interface AvailabilitySlotInput {
  weekday: number;
  start_time: string; // "HH:MM"
  end_time: string;
}

export interface Agent {
  id: string;
  business_id: string;
  type: string;
  instructions: string | null;
  intake_instructions: string | null;
  opening_message: string | null;
  tone: string;
  voice_agent_enabled: boolean;
  use_knowledge: boolean;
}

export interface AgentUpdate {
  instructions?: string | null;
  intake_instructions?: string | null;
  opening_message?: string | null;
  tone?: string;
  voice_agent_enabled?: boolean;
  use_knowledge?: boolean;
}

export type BookingStatus = "scheduled" | "completed" | "cancelled" | "no_show";

// Where a lead stands. The AI sets new / booked; the owner taps the rest.
export type LeadStage = "new" | "booked" | "quoted" | "completed" | "lost";

// Why a lead was lost, picked when marking it Lost.
export type LostReason =
  | "price"
  | "competitor"
  | "estimate_only"
  | "decided_not_to"
  | "no_response"
  | "out_of_scope"
  | "other";

export interface CustomerSummary {
  id: string;
  name: string | null;
  phone: string | null;
  address: string | null;
}

// ── Contacts (docs/plans/contacts-and-campaigns.md) ──────────────────────────

/** How far a contact's most recent request got; null when they have no conversation or lead. */
export type ContactStage = "contacted" | "lead" | "booked" | "quoted" | "completed" | "lost";

/** One row of the Contacts list: the person plus their derived stage and dates. */
export interface ContactRow {
  id: string;
  name: string | null;
  phone: string | null; // E.164
  email: string | null;
  address: string | null;
  created_at: string;
  source: "conversation" | "import" | "owner"; // where the contact came from
  stage: ContactStage | null;
  stage_changed_at: string | null; // when their latest lead's stage last changed
  lost_reason: LostReason | null; // their latest lead's, when Lost
  is_customer: boolean; // work completed, or said they're a past customer: the Customer badge
  is_filtered: boolean; // hidden: all their conversations were spam, vendors, wrong numbers or job seekers
  last_contact_at: string | null; // when their most recent conversation started
  last_job_at: string | null; // start of their most recent completed booking
  latest_service: string | null; // service on their most recent lead
}

/** A page of contacts plus the counts behind the filter chips. */
export interface ContactList {
  contacts: ContactRow[];
  total: number; // matching the current filters, for paging
  all_count: number; // every visible contact matching the search
  filtered_count: number; // contacts hidden as spam, vendors, wrong numbers, job seekers
  quote_waiting_count: number; // quoted 2+ days ago with no answer: the follow-up list
  past_appointment_count: number; // Booked, visit ended, no outcome recorded yet
  customer_count: number; // contacts with the Customer badge
  stage_counts: Record<ContactStage, number>;
}

export interface ContactConversation {
  id: string;
  channel: string; // chat | phone | sms
  status: string;
  created_at: string;
  lead_id: string | null;
  escalation_status: string | null;
  caller_type: string | null; // prospect | existing_customer | spam | vendor | wrong_number | job_seeker | unsure
  caller_type_reason: string | null;
  message_count: number; // 0 once the 7-day transcript purge ran
}

export interface ContactLead {
  id: string;
  stage: string;
  service_name: string | null;
  conversation_summary: string | null;
  created_at: string;
}

export interface ContactBooking {
  id: string;
  start_time: string;
  status: string;
  service_name: string | null;
  business_timezone: string; // IANA zone
}

/** One entry in a contact's edit history. */
export interface ContactEditEntry {
  id: string;
  edited_by: "owner" | "ai";
  edited_by_email: string | null;
  field: string;
  old_value: string | null;
  new_value: string | null;
  created_at: string;
}

export interface ContactDetail extends ContactRow {
  conversations: ContactConversation[];
  leads: ContactLead[];
  bookings: ContactBooking[];
  edits: ContactEditEntry[]; // newest first
}

/** A contact field a CSV column can be mapped to. */
export type ImportField =
  | "name"
  | "first_name"
  | "last_name"
  | "phone"
  | "email"
  | "address"
  | "last_service_date";

/** One row of an import preview the owner should look at. */
export interface ImportPreviewRow {
  line: number; // the line in their file (the header is line 1)
  name: string | null;
  phone: string | null;
  email: string | null;
  outcome: "new" | "update" | "possible_duplicate" | "skip";
  note: string | null;
  match_name: string | null; // the contact it matches or resembles
}

/** What importing a file would do, before anything is saved. */
export interface ImportPreview {
  headers: string[];
  mapping: Record<ImportField, string | null>;
  rows_total: number;
  new_count: number;
  update_count: number;
  possible_duplicate_count: number;
  skip_count: number;
  possible_duplicates: ImportPreviewRow[];
  skipped: ImportPreviewRow[];
  confirmation_text: string;
}

export interface ContactImportResult {
  id: string;
  rows_total: number;
  created_count: number;
  updated_count: number;
  skipped_count: number;
  created_at: string;
}

// ── Email campaigns (Contacts M6) ──────────────────────────────────────────

/** Which contacts a campaign goes to. Omitted fields don't filter. */
export interface CampaignFilters {
  stage?: ContactStage;
  customers_only?: boolean;
  lost_reason?: LostReason;
  no_job_in_days?: number; // last job longer ago than this, or never
  source?: "conversation" | "import" | "owner";
}

/** Who a campaign would reach. */
export interface CampaignPreview {
  will_send: number;
  matching: number;
  no_email: number;
  unsubscribed: number;
  recently_emailed: number; // got a campaign email in the last 7 days
}

export interface Campaign {
  id: string;
  subject: string;
  body: string;
  filters_json: Record<string, unknown>;
  status: "sending" | "sent" | "paused";
  paused_reason: string | null;
  recipients_count: number;
  sent_count: number;
  skipped_count: number;
  bounce_count: number;
  complaint_count: number;
  created_by_email: string;
  created_at: string;
  finished_at: string | null;
}

export interface CampaignSettings {
  email_ready: boolean; // customer email is set up
  mailing_address: string | null; // required in every footer
  paused_reason: string | null; // set when too many spam complaints paused campaigns
}

/** Fields an owner can fix. Send only what changed; null clears a field. */
export interface ContactUpdate {
  name?: string | null;
  phone?: string | null;
  email?: string | null;
  address?: string | null;
}

export type ContactSort = "last_contact" | "last_job" | "name";

export interface ContactListParams {
  q?: string;
  stage?: ContactStage;
  customersOnly?: boolean;
  filtered?: boolean; // list the hidden contacts instead
  quoteWaiting?: boolean; // only quotes with no answer for 2+ days
  pastAppointment?: boolean; // only Booked contacts whose visit passed with no outcome
  sort?: ContactSort;
  limit?: number;
  offset?: number;
}

export interface Lead {
  id: string;
  business_id: string;
  customer_id: string | null;
  customer: CustomerSummary | null;
  stage: LeadStage;
  stage_changed_at: string | null; // when the stage last changed
  lost_reason: LostReason | null; // set when stage is "lost"
  lost_note: string | null;
  service_id: string | null;
  service_name: string | null;
  source: string | null;
  intake_json: Record<string, unknown>;
  conversation_summary: string | null;
  score: number | null;
  created_at: string;
  updated_at: string;
}

export interface Booking {
  id: string;
  business_id: string;
  // IANA timezone (e.g. "America/Los_Angeles") for the owning business.
  // Used to render start/end/created/updated in business-local time on the
  // dashboard, so display stays correct regardless of where the dashboard
  // server runs (Vercel containers default to UTC). Nullable because older
  // booking-mutating endpoints may not have populated it yet — callers
  // should fall back to the browser timezone when this is null.
  business_timezone: string | null;
  lead_id: string | null;
  customer_id: string | null;
  customer_name: string | null;
  customer_phone: string | null;
  customer_address: string | null;
  service_id: string | null;
  service_name: string | null;
  provider_id: string | null;
  provider_name: string | null;
  start_time: string;
  end_time: string;
  status: BookingStatus;
  external_system: string | null;
  external_booking_id: string | null;
  sync_status: string;
  sync_error_reason: string | null;
  // Google Meet (or other) video-call link when the business has video
  // meetings enabled and the booking synced to Google Calendar. Null otherwise.
  meeting_url: string | null;
  owner_approved_at: string | null;
  created_at: string;
  updated_at: string;
  // Only on the response to a move the owner made: what happened to the text
  // telling the customer the new time ("sent", "opted_out",
  // "no_phone", …). See lib/moved-text-notice.ts for what each one means.
  customer_text_status?: string | null;
}

/** A read-only event from the owner's Google Calendar, shown on /calendar for context. */
export interface CalendarGoogleEvent {
  id: string; // Google's event id
  title: string; // event summary, or "Busy" when Google hides it
  start: string; // ISO UTC
  end: string; // ISO UTC, exclusive
  all_day: boolean;
  busy: boolean; // whether it blocks AI availability (free/declined events don't)
  html_link: string | null; // opens the event in Google Calendar
}

/**
 * Everything on the dashboard calendar for a range of days (GET /calendar).
 * `google.status` says how the Google read went: "not_connected" (nothing to
 * show), "ok", or "error" (show `google.error`; `events` is empty), so a
 * failed read never passes for an empty calendar.
 */
export interface CalendarData {
  timezone: string; // the business's IANA timezone; the grid is drawn in it
  start: string; // ISO UTC, local midnight of the first day
  end: string; // ISO UTC, local midnight after the last day
  bookings: Booking[]; // non-cancelled bookings overlapping the range
  google: {
    status: "not_connected" | "ok" | "error";
    events: CalendarGoogleEvent[];
    error: string | null;
  };
}

/**
 * Cached customer-sentiment read for a conversation, scored lazily when the
 * conversation is opened. Every field is nullable because this is stored in a
 * schemaless JSONB column — render defensively.
 */
export interface ConversationSentiment {
  // Widened to `string` on purpose: a conversation scored by an older prompt
  // can still hold a retired label (e.g. `frustrated`) until it is rescored.
  label: "positive" | "neutral" | "negative" | string | null;
  score: number | null; // 0-100; 0 = very negative, 50 = neutral
  reason: string | null; // one sentence on what drove the score; display only
  prompt_version: number | null; // which scorer prompt produced this read
  updated_at: string | null;
}

export type EscalationStatus = "needs_review" | "handled";
// customer_requested — the customer asked for a person.
// agent_judgment — the agent decided one was needed (complaint, out of
// scope, unresolved upset, or its own uncertainty).
// emergency — the customer confirmed an emergency (gas smell, flooding, ...).
export type EscalationTrigger = "customer_requested" | "agent_judgment" | "emergency";

export interface Conversation {
  id: string;
  business_id: string;
  customer_id: string | null;
  customer_name: string | null;
  customer_phone: string | null;
  lead_id: string | null;
  latest_message_body: string | null;
  channel: "chat" | "phone" | "sms" | "email";
  status: string;
  external_thread_id: string | null;
  sentiment: ConversationSentiment | null;
  // null = nothing needed. Set by the handoff_to_human agent tool; cleared or
  // reopened by an owner via updateConversation.
  escalation_status: EscalationStatus | null;
  escalation_trigger: EscalationTrigger | null;
  escalation_reason: string | null; // the agent's own sentence; display only
  escalation_handled_at: string | null;
  escalation_claimed_by?: string | null; // who took it via a claim link ("Tom")
  escalation_claimed_at?: string | null;
  taken_over_by?: string | null; // who from the team is in the web chat with the customer
  taken_over_at?: string | null;
  visitor_seen_at?: string | null; // the chat widget's last check-in
  created_at: string;
  updated_at: string;
}

export interface Message {
  id: string;
  conversation_id: string;
  direction: "in" | "out";
  sender_type: "customer" | "ai" | "owner";
  sender_name?: string | null; // the person's name on a team reply in a taken-over chat
  body: string;
  tool_calls_json: Record<string, unknown> | null;
  created_at: string;
}

/**
 * One owner SMS alert a conversation triggered. Nullable throughout because it
 * comes from the schemaless state_json column — render defensively.
 */
export interface OwnerNotification {
  event: "escalation" | "lead" | "booking" | string | null;
  to: string | null; // owner's notification phone, as configured
  // Result at send time: sent | skipped_no_creds | opted_out | invalid_number |
  // error. "sent" means Twilio accepted it, not that it was delivered.
  status: string | null;
  sid: string | null; // Twilio message SID, when accepted
  error: string | null;
  sent_at: string | null;
  // Set later by the Twilio status callback: delivered | undelivered | failed |
  // sent | ... . Null until a callback arrives (or WEBHOOK_URL isn't set).
  delivery_status: string | null;
  delivery_error_code: string | null; // Twilio ErrorCode, e.g. "30044"
  delivery_status_at: string | null;
  // Email fallback when the text didn't reach the owner (escalations only).
  fallback_channel?: string | null; // "email"
  fallback_to?: string[]; // owner login emails it went to
  // sent | skipped_no_creds | no_recipient | error
  fallback_status?: string | null;
  fallback_error?: string | null;
  fallback_at?: string | null;
}

// One person on the business's alert list (api/app/models AlertRecipient).
export interface AlertRecipient {
  id: string;
  position: number; // order on the list; live transfers ring in this order
  name: string;
  phone: string | null; // E.164
  email: string | null;
  sms_enabled: boolean;
  email_enabled: boolean;
  takes_live_calls: boolean;
  // pending: waiting for their YES reply; granted: replied YES; declined: replied STOP
  sms_consent: "pending" | "granted" | "declined";
  sms_consent_at: string | null;
  consent_requested_at: string | null; // when the last "Reply YES" text went out
}

export type AlertRecipientInput = Pick<
  AlertRecipient,
  "name" | "phone" | "email" | "sms_enabled" | "email_enabled" | "takes_live_calls"
>;

// When the AI may ring the team live during a phone emergency (app.models.LIVE_TRANSFER_MODES).
export type LiveTransferMode = "off" | "after_hours" | "always";
// When it may ring them for a caller who asks for a person
// (app.models.LIVE_TRANSFER_PERSON_MODES): never during the day.
export type LiveTransferPersonMode = "off" | "after_hours";

export interface LiveTransferSetting {
  mode: LiveTransferMode; // for a confirmed emergency
  person_mode: LiveTransferPersonMode; // for "can I talk to someone"
  people: number; // how many people would be rung (takes live calls, usable phone)
}

// One emergency situation and the fixed safety words the AI reads out.
export interface EmergencyRule {
  symptom: string;
  safety: string | null;
}

export interface EmergencyRules {
  universal: EmergencyRule[]; // always on, not editable
  rules: EmergencyRule[]; // this business's list (or its industry defaults)
  is_default: boolean; // true when `rules` are the industry defaults
}

export interface ConversationWithMessages extends Conversation {
  system_prompt: string | null;
  state_json: Record<string, unknown>;
  owner_notifications: OwnerNotification[]; // oldest first
  messages: Message[];
}

export interface Followup {
  id: string;
  business_id: string;
  lead_id: string | null;
  booking_id: string | null;
  trigger_type: string;
  channel: string;
  due_at: string;
  status: string;
  message_template_id: string | null;
  payload_json: Record<string, unknown>;
  sent_at: string | null;
}

export interface ActivityItem {
  kind: "booking" | "lead" | "recovery" | "followup";
  text: string;
  occurred_at: string;
  lead_id?: string;
  booking_id?: string;
  lead_stage?: string;
}

export interface OverviewData {
  total_leads: number;
  leads_last_30d: number;
  bookings_total: number;
  bookings_last_30d: number;
  bookings_future: number;
  bookings_today: number;
  recovered_revenue_total: number;
  recovered_revenue_30d: number;
  followups_overdue: number;
  sync_errors: number;
  bookings_from_recovery_today: number;
  quotes_waiting: number; // leads quoted 2+ days ago with no answer
  jobs_completed_30d: number; // leads marked Completed in the last 30 days
  recent_activity: ActivityItem[];
}

export interface Integration {
  id: string;
  provider: string;
  calendar_id: string | null;
  created_at: string;
}

export interface KnowledgeSource {
  id: string;
  business_id: string;
  source_type: "url" | "text" | "pdf";
  name: string;
  status: "pending" | "indexing" | "indexed" | "failed" | "crawling";
  source_uri: string | null;
  content: string | null;
  chunk_count: number;
  crawl_mode: "exact" | "path" | "domain";
  crawl_limit: number | null;
  created_at: string;
}

export interface DiscoveredUrl {
  url: string;
  title: string;
}

export interface CrawlBatchItem {
  url: string;
  name: string;
}

// Knowledge sources are created via multipart/form-data (supports PDF file upload).
// Build a FormData with fields: source_type, name, and one of: content, source_uri, file.

/** The contact list's query string (list and export take the same filters). */
function contactListQuery(opts: ContactListParams): string {
  const params = new URLSearchParams();
  if (opts.q) params.set("q", opts.q);
  if (opts.stage) params.set("stage", opts.stage);
  if (opts.customersOnly) params.set("customers_only", "true");
  if (opts.filtered) params.set("filtered", "true");
  if (opts.quoteWaiting) params.set("quote_waiting", "true");
  if (opts.pastAppointment) params.set("past_appointment", "true");
  if (opts.sort) params.set("sort", opts.sort);
  if (opts.limit) params.set("limit", String(opts.limit));
  if (opts.offset) params.set("offset", String(opts.offset));
  return params.toString();
}

// ── Client factory ───────────────────────────────────────────────────────────

export function makeApi(extraHeaders: Record<string, string> = {}) {
  function cookieBusinessHeader(): Record<string, string> {
    if (typeof window === "undefined") return {};
    const m = document.cookie.match(
      new RegExp(`(?:^|; )${ACTING_BUSINESS_COOKIE}=([^;]*)`),
    );
    return m ? { "X-Avansa-Acting-Business-Id": decodeURIComponent(m[1]) } : {};
  }

  async function request<T>(path: string, init?: RequestInit): Promise<T> {
    const authHeader = await browserAuthHeader();
    const res = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers: {
        "Content-Type": "application/json",
        ...authHeader,
        ...cookieBusinessHeader(),
        ...extraHeaders,
        ...(init?.headers ?? {}),
      },
      cache: "no-store",
    });
    if (!res.ok) {
      const body = await res.text().catch(() => "");
      throw new Error(`API ${res.status}: ${body || res.statusText}`);
    }
    if (res.status === 204) return undefined as T;
    return res.json() as Promise<T>;
  }

  // For multipart/form-data uploads — must NOT set Content-Type so the browser
  // can set it automatically with the correct multipart boundary.
  async function requestMultipart<T>(path: string, form: FormData, method = "POST"): Promise<T> {
    const authHeader = await browserAuthHeader();
    const res = await fetch(`${API_BASE}${path}`, {
      method,
      body: form,
      headers: {
        ...authHeader,
        ...cookieBusinessHeader(),
        ...extraHeaders,
      },
      cache: "no-store",
    });
    if (!res.ok) {
      const body = await res.text().catch(() => "");
      throw new Error(`API ${res.status}: ${body || res.statusText}`);
    }
    return res.json() as Promise<T>;
  }

  // For file downloads (CSV export): returns the body as a Blob. The caller
  // names the file: the API is on another origin and CORS doesn't expose its
  // Content-Disposition header to the dashboard.
  async function requestFile(path: string): Promise<Blob> {
    const authHeader = await browserAuthHeader();
    const res = await fetch(`${API_BASE}${path}`, {
      headers: { ...authHeader, ...cookieBusinessHeader(), ...extraHeaders },
      cache: "no-store",
    });
    if (!res.ok) {
      const body = await res.text().catch(() => "");
      throw new Error(`API ${res.status}: ${body || res.statusText}`);
    }
    return res.blob();
  }

  return {
    health: () => request<{ status: string; env: string; version: string }>("/healthz"),

    getOverview: () => request<OverviewData>("/api/v1/overview"),

    listConversations: (opts?: { leadId?: string; escalationStatus?: EscalationStatus }) => {
      const params = new URLSearchParams();
      if (opts?.leadId) params.set("lead_id", opts.leadId);
      if (opts?.escalationStatus) params.set("escalation_status", opts.escalationStatus);
      const qs = params.toString();
      return request<Conversation[]>(`/api/v1/conversations${qs ? `?${qs}` : ""}`);
    },

    listLeads: (stage?: LeadStage) =>
      request<Lead[]>(`/api/v1/leads${stage ? `?stage=${stage}` : ""}`),

    getLead: (id: string) => request<Lead>(`/api/v1/leads/${id}`),

    listContacts: (opts: ContactListParams = {}) => {
      const qs = contactListQuery(opts);
      return request<ContactList>(`/api/v1/contacts${qs ? `?${qs}` : ""}`);
    },

    /** The contacts the list shows with these filters, every page, as a CSV file. Owner only. */
    exportContacts: (opts: Omit<ContactListParams, "limit" | "offset"> = {}) => {
      const qs = contactListQuery(opts);
      return requestFile(`/api/v1/contacts/export${qs ? `?${qs}` : ""}`);
    },

    getContact: (id: string) => request<ContactDetail>(`/api/v1/contacts/${id}`),

    updateContact: (id: string, data: ContactUpdate) =>
      request<ContactDetail>(`/api/v1/contacts/${id}`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),

    confirmRealContact: (id: string) =>
      request<ContactDetail>(`/api/v1/contacts/${id}/confirm-real`, { method: "POST" }),

    previewContactImport: (file: File, mapping?: Record<string, string | null>) => {
      const form = new FormData();
      form.append("file", file);
      if (mapping) form.append("mapping", JSON.stringify(mapping));
      return requestMultipart<ImportPreview>("/api/v1/contacts/import/preview", form);
    },

    runContactImport: (
      file: File,
      opts: {
        mapping: Record<string, string | null>;
        pastCustomers: boolean;
        addPossibleDuplicates: boolean;
      },
    ) => {
      const form = new FormData();
      form.append("file", file);
      form.append("mapping", JSON.stringify(opts.mapping));
      form.append("confirmed", "true");
      form.append("past_customers", String(opts.pastCustomers));
      form.append("add_possible_duplicates", String(opts.addPossibleDuplicates));
      return requestMultipart<ContactImportResult>("/api/v1/contacts/import", form);
    },

    mergeContact: (id: string, otherId: string, takeFromOther: ("name" | "phone" | "email" | "address")[]) =>
      request<ContactDetail>(`/api/v1/contacts/${id}/merge`, {
        method: "POST",
        body: JSON.stringify({ other_id: otherId, take_from_other: takeFromOther }),
      }),

    sendEmailDraft: (conversationId: string, body: string) =>
      request<{ status: string }>(`/api/v1/email/conversations/${conversationId}/send-draft`, {
        method: "POST",
        body: JSON.stringify({ body }),
      }),

    discardEmailDraft: (conversationId: string) =>
      request<{ status: string }>(`/api/v1/email/conversations/${conversationId}/discard-draft`, {
        method: "POST",
      }),

    getEmailSettings: () => request<{ replies_need_approval: boolean }>("/api/v1/email/settings"),

    updateEmailSettings: (repliesNeedApproval: boolean) =>
      request<{ replies_need_approval: boolean }>("/api/v1/email/settings", {
        method: "PUT",
        body: JSON.stringify({ replies_need_approval: repliesNeedApproval }),
      }),

    listCampaigns: () => request<Campaign[]>("/api/v1/campaigns"),

    getCampaignSettings: () => request<CampaignSettings>("/api/v1/campaigns/settings"),

    saveMailingAddress: (mailingAddress: string) =>
      request<CampaignSettings>("/api/v1/campaigns/settings", {
        method: "PUT",
        body: JSON.stringify({ mailing_address: mailingAddress }),
      }),

    previewCampaign: (filters: CampaignFilters) =>
      request<CampaignPreview>("/api/v1/campaigns/preview", {
        method: "POST",
        body: JSON.stringify(filters),
      }),

    draftCampaign: (goal: string) =>
      request<{ subject: string; body: string }>("/api/v1/campaigns/draft", {
        method: "POST",
        body: JSON.stringify({ goal }),
      }),

    startCampaign: (data: { subject: string; body: string; filters: CampaignFilters }) =>
      request<Campaign>("/api/v1/campaigns", { method: "POST", body: JSON.stringify(data) }),

    pauseCampaign: (id: string) => request<Campaign>(`/api/v1/campaigns/${id}/pause`, { method: "POST" }),

    resumeCampaign: (id: string) => request<Campaign>(`/api/v1/campaigns/${id}/resume`, { method: "POST" }),

    deleteContact: (id: string) =>
      request<void>(`/api/v1/contacts/${id}`, { method: "DELETE" }),

    updateLead: (
      id: string,
      data: { stage?: LeadStage; lost_reason?: LostReason; lost_note?: string; score?: number },
    ) =>
      request<Lead>(`/api/v1/leads/${id}`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),

    getConversation: (id: string) =>
      request<ConversationWithMessages>(`/api/v1/conversations/${id}`),

    updateConversation: (id: string, data: { escalation_status: EscalationStatus }) =>
      request<Conversation>(`/api/v1/conversations/${id}`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),

    listBookings: (upcomingOnly = true) =>
      request<Booking[]>(`/api/v1/bookings?upcoming_only=${upcomingOnly}`),

    getBooking: (id: string) => request<Booking>(`/api/v1/bookings/${id}`),

    // Bookings plus the owner's Google Calendar events for business-local
    // days startDate..endDate inclusive ("YYYY-MM-DD"; at most 42 days).
    getCalendar: (startDate: string, endDate: string) =>
      request<CalendarData>(
        `/api/v1/calendar?start_date=${startDate}&end_date=${endDate}`,
      ),

    updateBooking: (id: string, data: { status?: BookingStatus; start_time?: string; end_time?: string }) =>
      request<Booking>(`/api/v1/bookings/${id}`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),

    // Retry pushing an errored booking to Google Calendar (after reconnecting).
    resyncBooking: (id: string) =>
      request<Booking>(`/api/v1/bookings/${id}/resync`, { method: "POST" }),

    listFollowups: (status?: string) =>
      request<Followup[]>(`/api/v1/followups${status ? `?status=${status}` : ""}`),

    getBusiness: () => request<Business>("/api/v1/business"),

    updateBusiness: (data: {
      name?: string;
      timezone?: string;
      business_phone?: string;
      settings_json?: Record<string, unknown>;
    }) =>
      request<Business>("/api/v1/business", {
        method: "PATCH",
        body: JSON.stringify(data),
      }),

    listAgents: () => request<Agent[]>("/api/v1/agents"),

    updateAgent: (id: string, data: AgentUpdate) =>
      request<Agent>(`/api/v1/agents/${id}`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),

    deployToVapi: () =>
      request<{ vapi_assistant_id: string; deployed_at: string }>("/api/v1/agents/deploy", {
        method: "POST",
      }),

    provisionPhone: (areaCode?: string) =>
      request<{ phone_number: string }>("/api/v1/agents/provision-phone", {
        method: "POST",
        body: JSON.stringify({ area_code: areaCode ?? null }),
      }),

    listServices: () => request<ServiceCatalogItem[]>("/api/v1/services"),

    createService: (data: {
      name: string;
      duration_min: number;
      price_range_min?: number | null;
      price_range_max?: number | null;
      price_note?: string | null;
      required_skills_json?: string[];
    }) =>
      request<ServiceCatalogItem>("/api/v1/services", {
        method: "POST",
        body: JSON.stringify(data),
      }),

    updateService: (
      id: string,
      data: {
        name?: string;
        duration_min?: number;
        price_range_min?: number | null;
        price_range_max?: number | null;
        price_note?: string | null;
        required_skills_json?: string[];
      }
    ) =>
      request<ServiceCatalogItem>(`/api/v1/services/${id}`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),

    deleteService: (id: string) =>
      request<void>(`/api/v1/services/${id}`, { method: "DELETE" }),

    listProviders: () => request<Provider[]>("/api/v1/providers"),

    replaceProviderAvailability: (
      providerId: string,
      slots: AvailabilitySlotInput[]
    ) =>
      request<ProviderAvailability[]>(
        `/api/v1/providers/${providerId}/availability`,
        { method: "PUT", body: JSON.stringify({ slots }) }
      ),

    // Replaces the staff member's whole skills list; returns the cleaned tags.
    replaceProviderSkills: (providerId: string, skills: string[]) =>
      request<string[]>(`/api/v1/providers/${providerId}/skills`, {
        method: "PUT",
        body: JSON.stringify({ skills }),
      }),

    getMe: () =>
      request<{
        id: string;
        email: string;
        role: "owner" | "staff";
        platform_admin: boolean;
        home_business_id: string;
        acting_business_id: string;
        memberships: {
          business_id: string;
          business_name: string;
          role: "owner" | "staff";
        }[];
      }>("/api/v1/me"),

    listAdminBusinesses: () =>
      request<{ items: Business[]; total: number }>("/api/v1/admin/businesses")
        .then((r) => r.items),

    createAdminBusiness: (data: {
      name: string;
      vertical: string;
      timezone?: string;
      business_phone?: string | null;
      plan?: string;
      settings_json?: Record<string, unknown>;
    }) =>
      request<Business>("/api/v1/admin/businesses", {
        method: "POST",
        body: JSON.stringify(data),
      }),

    inviteAdminOwner: (businessId: string, email: string) =>
      request<{
        user: { id: string; email: string; role: string };
        invite_url: string | null;
        via_stub: boolean;
        already_member: boolean;
        already_registered: boolean;
        recovery_sent: boolean;
      }>(`/api/v1/admin/businesses/${businessId}/owner`, {
        method: "POST",
        body: JSON.stringify({ email, role: "owner" }),
      }),

    /** Release a business's AI phone line (Vapi + Twilio). `released_number`
     *  is null when the business had no line. */
    releaseAdminBusinessPhone: (businessId: string) =>
      request<{ released_number: string | null }>(
        `/api/v1/admin/businesses/${businessId}/release-phone`,
        { method: "POST" }
      ),

    listTeamUsers: () =>
      request<
        Array<{
          id: string;
          business_id: string;
          email: string;
          role: "owner" | "staff";
          platform_admin: boolean;
          created_at: string;
        }>
      >("/api/v1/team/users"),

    inviteTeamUser: (email: string, role: "owner" | "staff" = "staff") =>
      request<{
        user: {
          id: string;
          email: string;
          role: "owner" | "staff";
        };
        invite_url: string | null;
        via_stub: boolean;
        already_member: boolean;
        already_registered: boolean;
        recovery_sent: boolean;
      }>("/api/v1/team/users/invite", {
        method: "POST",
        body: JSON.stringify({ email, role }),
      }),

    removeTeamUser: (userId: string) =>
      request<void>(`/api/v1/team/users/${userId}`, { method: "DELETE" }),

    // Web chat takeover from the Inbox (api/app/api/v1/conversations.py).
    takeOverChat: (conversationId: string) =>
      request<Conversation>(`/api/v1/conversations/${conversationId}/takeover`, { method: "POST" }),

    handBackChat: (conversationId: string) =>
      request<Conversation>(`/api/v1/conversations/${conversationId}/handback`, { method: "POST" }),

    // Replying takes the chat over first, so the AI and the person never both answer.
    replyToChat: (conversationId: string, body: string) =>
      request<Message>(`/api/v1/conversations/${conversationId}/reply`, {
        method: "POST",
        body: JSON.stringify({ body }),
      }),

    // Settings → Team & alerts (api/app/api/v1/alerts.py).
    listAlertRecipients: () => request<AlertRecipient[]>("/api/v1/alerts/recipients"),

    addAlertRecipient: (data: AlertRecipientInput) =>
      request<AlertRecipient>("/api/v1/alerts/recipients", {
        method: "POST",
        body: JSON.stringify(data),
      }),

    updateAlertRecipient: (id: string, data: AlertRecipientInput) =>
      request<AlertRecipient>(`/api/v1/alerts/recipients/${id}`, {
        method: "PATCH",
        body: JSON.stringify(data),
      }),

    removeAlertRecipient: (id: string) =>
      request<void>(`/api/v1/alerts/recipients/${id}`, { method: "DELETE" }),

    reorderAlertRecipients: (ids: string[]) =>
      request<AlertRecipient[]>("/api/v1/alerts/recipients/order", {
        method: "PUT",
        body: JSON.stringify({ ids }),
      }),

    resendAlertConsent: (id: string) =>
      request<AlertRecipient>(`/api/v1/alerts/recipients/${id}/request-consent`, {
        method: "POST",
      }),

    getEmergencyRules: () => request<EmergencyRules>("/api/v1/alerts/emergency-rules"),

    // When the AI may put a phone caller through to the team, live.
    getLiveTransfer: () => request<LiveTransferSetting>("/api/v1/alerts/live-transfer"),

    setLiveTransfer: (mode: LiveTransferMode, personMode: LiveTransferPersonMode) =>
      request<LiveTransferSetting>("/api/v1/alerts/live-transfer", {
        method: "PUT",
        body: JSON.stringify({ mode, person_mode: personMode }),
      }),

    // `rules: null` goes back to the industry defaults.
    setEmergencyRules: (rules: EmergencyRule[] | null) =>
      request<EmergencyRules>("/api/v1/alerts/emergency-rules", {
        method: "PUT",
        body: JSON.stringify({ rules }),
      }),

    listIntegrations: () =>
      request<Integration[]>("/api/v1/integrations"),

    getGoogleAuthUrl: () =>
      request<{ url: string }>("/api/v1/integrations/google/auth-url"),

    disconnectGoogle: () =>
      request<void>("/api/v1/integrations/google", { method: "DELETE" }),

    listKnowledgeSources: () =>
      request<KnowledgeSource[]>("/api/v1/knowledge"),

    getKnowledgeSource: (id: string) =>
      request<KnowledgeSource>(`/api/v1/knowledge/${id}`),

    createKnowledgeSource: (form: FormData) =>
      requestMultipart<KnowledgeSource>("/api/v1/knowledge", form),

    updateKnowledgeSource: (id: string, form: FormData) =>
      requestMultipart<KnowledgeSource>(`/api/v1/knowledge/${id}`, form, "PATCH"),

    deleteKnowledgeSource: (id: string) =>
      request<void>(`/api/v1/knowledge/${id}`, { method: "DELETE" }),

    discoverKnowledgeUrls: (source_uri: string, crawl_mode: string, crawl_limit: number) =>
      request<DiscoveredUrl[]>("/api/v1/knowledge/discover", {
        method: "POST",
        body: JSON.stringify({ source_uri, crawl_mode, crawl_limit }),
      }),

    crawlBatch: (items: CrawlBatchItem[]) =>
      request<KnowledgeSource[]>("/api/v1/knowledge/crawl-batch", {
        method: "POST",
        body: JSON.stringify(items),
      }),
  };
}

// Default client — for client components and the sidebar switcher.
// Server components should use serverApi() from lib/server-api.ts instead.
export const api = makeApi();
