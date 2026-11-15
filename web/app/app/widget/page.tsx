"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";

const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE_URL || "http://localhost:8000";

// Resize bounds for the chat panel. The panel is anchored bottom-right, so the
// user drags its top-left corner to resize. MIN keeps it usable; the max is
// derived at render time from the available window (the iframe, when embedded).
const MIN_W = 300;
const MIN_H = 380;
const DEFAULT_W = 360;
const DEFAULT_H = 520;
// Slack between the panel and the surrounding iframe: the panel keeps
// marginRight 20 / marginBottom 80, plus a little breathing room on the other
// two sides so the drag handle isn't flush against the iframe edge.
const GAP_X = 40; // marginRight (20) + left slack (20)
const GAP_Y = 100; // marginBottom (80) + top slack (20)

function clampSize(
  raw: { w: number; h: number },
  bounds: { w: number; h: number },
) {
  return {
    width: Math.min(Math.max(raw.w, MIN_W), Math.max(MIN_W, bounds.w - GAP_X)),
    height: Math.min(Math.max(raw.h, MIN_H), Math.max(MIN_H, bounds.h - GAP_Y)),
  };
}

interface Message {
  id: string;
  // user: the customer; ai: the assistant; human: a person from the team who
  // took over the chat; notice: a line like "Tom joined the chat".
  role: "user" | "ai" | "human" | "notice";
  body: string;
  senderName?: string; // for "human" messages
}

// How often the open widget checks for messages it didn't ask for: a team
// member's replies after they take over the chat (api/app/api/v1/chat.py,
// GET /chat/messages).
const POLL_INTERVAL_MS = 3000;

// One message from GET /chat/messages (app.schemas.ChatPolledMessage).
interface PolledMessage {
  id: string;
  sender_type: "customer" | "ai" | "owner";
  sender_name: string | null;
  body: string;
}

// The widget is an iframe that widget.js injects again on every page load of
// the business's site, so it remounts on each navigation. To keep one chat
// going while the visitor clicks from Home to Services, the conversation id
// is saved in sessionStorage, which lasts as long as the browser tab (it
// survives navigation and refresh, and is gone when the tab closes, so a
// visitor coming back days later starts fresh). One key per business, since
// a browser can have chats with more than one business's widget.
function savedConversationKey(businessId: string): string {
  return `avansa:chat:${businessId}`;
}

// Storage can be blocked (some privacy settings, private windows) and then
// throws; the chat still works, it just won't survive a page change.
function readSavedConversation(businessId: string): string | null {
  try {
    return window.sessionStorage.getItem(savedConversationKey(businessId));
  } catch {
    return null;
  }
}

function saveConversation(businessId: string, conversationId: string): void {
  try {
    window.sessionStorage.setItem(savedConversationKey(businessId), conversationId);
  } catch {
    // Blocked storage: the chat works for this page; see readSavedConversation.
  }
}

function forgetConversation(businessId: string): void {
  try {
    window.sessionStorage.removeItem(savedConversationKey(businessId));
  } catch {
    // Blocked storage: nothing was saved, so there's nothing to forget.
  }
}

// How a message from the server shows in the widget.
function toWidgetMessage(m: PolledMessage): Message {
  if (m.sender_type === "customer") return { id: m.id, role: "user", body: m.body };
  if (m.sender_type === "owner") {
    return { id: m.id, role: "human", body: m.body, senderName: m.sender_name ?? undefined };
  }
  return { id: m.id, role: "ai", body: m.body };
}

// The widget renders message text as a plain text node, so links would
// otherwise show up as dead text — or, worse, as duplicated raw markdown when
// the agent emits [text](url). Turn both markdown links and bare URLs into a
// single clickable anchor each. (The model keeps emitting markdown regardless
// of the system prompt, so we render it rather than fight it.)
//   group 1/2 → markdown [label](url); group 3 → bare URL.
const LINK_RE =
  /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<]+[^\s<.,:;"')\]])/g;

function renderBody(body: string) {
  const nodes: (string | JSX.Element)[] = [];
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  LINK_RE.lastIndex = 0;
  while ((match = LINK_RE.exec(body)) !== null) {
    if (match.index > lastIndex) nodes.push(body.slice(lastIndex, match.index));
    const href = match[2] ?? match[3];
    const label = match[1] ?? match[3];
    nodes.push(
      <a
        key={match.index}
        href={href}
        target="_blank"
        rel="noopener noreferrer"
        style={{ color: "inherit", textDecoration: "underline" }}
      >
        {label}
      </a>,
    );
    lastIndex = match.index + match[0].length;
  }
  if (lastIndex < body.length) nodes.push(body.slice(lastIndex));
  return nodes;
}

function ChatWidget() {
  const params = useSearchParams();
  const businessId = params.get("businessId") ?? "";

  const [open, setOpen] = useState(false);
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  // Who from the team has taken over the chat, if anyone. While set, the AI
  // is silent and their replies arrive through polling.
  // Kept in a ref (read by the polling loop), not state: nothing renders it.
  const humanRef = useRef<string | null>(null);
  // Server message ids already on screen, so polling never shows one twice.
  const seenIds = useRef<Set<string>>(new Set());
  // The poll cursor (the server's time from the last check).
  const pollCursor = useRef<string | null>(null);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const greetingSent = useRef(false);

  // User-resizable panel. `bounds` is the available space (the iframe's own
  // window when embedded, the browser window otherwise); `size` is the current
  // panel size, clamped to those bounds. Refs mirror the live values so the
  // drag listeners (attached once per drag) always read fresh state instead of
  // a stale closure — without that, the panel could shrink but never grow past
  // the size it had when the drag began.
  const [bounds, setBounds] = useState(() =>
    typeof window !== "undefined"
      ? { w: window.innerWidth, h: window.innerHeight }
      : { w: DEFAULT_W + GAP_X, h: DEFAULT_H + GAP_Y },
  );
  const [size, setSize] = useState({ w: DEFAULT_W, h: DEFAULT_H });
  const boundsRef = useRef(bounds);
  const sizeRef = useRef(size);
  const rawRef = useRef({ w: DEFAULT_W, h: DEFAULT_H });
  const dragStart = useRef<{ x: number; y: number; w: number; h: number } | null>(
    null,
  );
  boundsRef.current = bounds;
  sizeRef.current = size;

  // Ask the embedding page (widget.js) to grow/shrink the iframe so the panel
  // never gets clipped. No-ops when the page is viewed directly (not in an
  // iframe), where the window itself already provides the bounds.
  // `open` tells widget.js whether to size for the panel or shrink the iframe
  // to just the launcher, so a closed widget doesn't block the host page.
  const requestIframeSize = useCallback(
    (raw: { w: number; h: number }, isOpen = true) => {
      if (typeof window === "undefined" || window.parent === window) return;
      window.parent.postMessage(
        {
          source: "avansa-widget",
          type: "resize",
          open: isOpen,
          width: raw.w + GAP_X,
          height: raw.h + GAP_Y,
        },
        "*",
      );
    },
    [],
  );

  // Make the iframe body transparent so only the widget UI is visible
  useEffect(() => {
    document.documentElement.style.background = "transparent";
    document.body.style.background = "transparent";
  }, []);

  // Track the available space. Two signals feed `bounds`:
  //  1. this window's own `resize` (fires when the parent resizes the iframe);
  //  2. an explicit `bounds` message from widget.js reporting the size it
  //     actually granted — belt-and-suspenders for browsers where the iframe's
  //     internal resize event is unreliable.
  useEffect(() => {
    function applyBounds(w: number, h: number) {
      setBounds((prev) => (prev.w === w && prev.h === h ? prev : { w, h }));
      const c = clampSize(rawRef.current, { w, h });
      setSize({ w: c.width, h: c.height });
    }
    function onResize() {
      applyBounds(window.innerWidth, window.innerHeight);
    }
    function onMessage(e: MessageEvent) {
      const d = e.data;
      if (!d || d.source !== "avansa-widget-host") return;
      if (d.type === "bounds") {
        applyBounds(d.width, d.height);
      } else if (d.type === "open" || d.type === "close") {
        // Sent by window.__avansaChat.open()/close() on the host page.
        setOpen(d.type === "open");
      }
    }
    window.addEventListener("resize", onResize);
    window.addEventListener("message", onMessage);
    return () => {
      window.removeEventListener("resize", onResize);
      window.removeEventListener("message", onMessage);
    };
  }, []);

  const onResizeMove = useCallback(
    (e: MouseEvent | TouchEvent) => {
      const ds = dragStart.current;
      if (!ds) return;
      const pt = "touches" in e ? e.touches[0] : e;
      if (!pt) return;
      if (e.cancelable) e.preventDefault();
      // Panel is anchored bottom-right: dragging up/left enlarges it. Keep the
      // un-clamped desired size in rawRef and ask the parent to fit the iframe;
      // the panel then clamps to whatever space is currently available.
      const raw = {
        w: Math.max(MIN_W, ds.w + (ds.x - pt.clientX)),
        h: Math.max(MIN_H, ds.h + (ds.y - pt.clientY)),
      };
      rawRef.current = raw;
      requestIframeSize(raw);
      const c = clampSize(raw, boundsRef.current);
      setSize({ w: c.width, h: c.height });
    },
    [requestIframeSize],
  );

  const onResizeEnd = useCallback(() => {
    dragStart.current = null;
    window.removeEventListener("mousemove", onResizeMove);
    window.removeEventListener("mouseup", onResizeEnd);
    window.removeEventListener("touchmove", onResizeMove);
    window.removeEventListener("touchend", onResizeEnd);
    document.body.style.userSelect = "";
  }, [onResizeMove]);

  const onResizeStart = useCallback(
    (e: React.MouseEvent | React.TouchEvent) => {
      const pt = "touches" in e ? e.touches[0] : e;
      dragStart.current = {
        x: pt.clientX,
        y: pt.clientY,
        w: sizeRef.current.w,
        h: sizeRef.current.h,
      };
      window.addEventListener("mousemove", onResizeMove);
      window.addEventListener("mouseup", onResizeEnd);
      window.addEventListener("touchmove", onResizeMove, { passive: false });
      window.addEventListener("touchend", onResizeEnd);
      document.body.style.userSelect = "none";
    },
    [onResizeMove, onResizeEnd],
  );

  // When the panel opens, ask the parent to size the iframe to fit it (and to
  // shrink back when closed), so the embedded iframe always matches the panel.
  useEffect(() => {
    requestIframeSize(open ? rawRef.current : { w: 0, h: 0 }, open);
  }, [open, requestIframeSize]);

  // Auto-open on mount. If this tab already has a chat with this business
  // (the visitor came from another page of the site), show it again and
  // carry on; otherwise show the configured greeting. The ref guard prevents
  // a double-fire in React Strict Mode.
  useEffect(() => {
    if (!businessId || greetingSent.current) return;
    greetingSent.current = true;
    setOpen(true);

    // Loads the saved chat's messages. Returns false when there's nothing
    // to resume: no saved chat, or the server no longer has it (deleted, or
    // a bad id), or it can't be reached. Then the saved id is dropped and
    // the visitor gets a fresh chat, as before this feature.
    async function resumeSavedChat(): Promise<boolean> {
      const savedId = readSavedConversation(businessId);
      if (!savedId) return false;
      try {
        const query = new URLSearchParams({
          business_id: businessId,
          conversation_id: savedId,
          include_customer: "true",
        });
        const res = await fetch(`${API_BASE}/api/v1/chat/messages?${query}`, { cache: "no-store" });
        if (!res.ok) throw new Error(`API error ${res.status}`);
        const data = (await res.json()) as {
          messages: PolledMessage[];
          human: string | null;
          server_time: string;
        };
        if (data.messages.length === 0) throw new Error("saved chat has no messages");
        data.messages.forEach((m) => seenIds.current.add(m.id));
        pollCursor.current = data.server_time;
        humanRef.current = data.human;
        setMessages(data.messages.map(toWidgetMessage));
        setConversationId(savedId);
        return true;
      } catch {
        forgetConversation(businessId);
        return false;
      }
    }

    async function loadGreeting() {
      try {
        const res = await fetch(
          `${API_BASE}/api/v1/chat/config?business_id=${encodeURIComponent(businessId)}`
        );
        if (!res.ok) throw new Error(`API error ${res.status}`);
        const data = (await res.json()) as { opening_message: string };
        setMessages([
          {
            id: crypto.randomUUID(),
            role: "ai",
            body: data.opening_message,
          },
        ]);
      } catch {
        setMessages([
          {
            id: crypto.randomUUID(),
            role: "ai",
            body: "Hi there! How can I help you today?",
          },
        ]);
      }
    }

    void (async () => {
      if (!(await resumeSavedChat())) await loadGreeting();
    })();
  }, [businessId]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  // While the chat is open, check for messages the widget didn't ask for: a
  // team member's replies once they take over, or the AI's "nobody could
  // join" note. Also tells the server the customer is still on the page.
  useEffect(() => {
    if (!open || !businessId || !conversationId) return;
    let cancelled = false;
    async function check() {
      const query = new URLSearchParams({ business_id: businessId, conversation_id: conversationId! });
      if (pollCursor.current) query.set("after", pollCursor.current);
      try {
        const res = await fetch(`${API_BASE}/api/v1/chat/messages?${query}`, { cache: "no-store" });
        if (!res.ok || cancelled) return;
        const data = (await res.json()) as {
          messages: PolledMessage[];
          human: string | null;
          server_time: string;
        };
        pollCursor.current = data.server_time;
        const fresh = data.messages.filter((m) => !seenIds.current.has(m.id));
        fresh.forEach((m) => seenIds.current.add(m.id));
        const previous = humanRef.current;
        humanRef.current = data.human;
        const notices: Message[] = [];
        if (data.human && data.human !== previous) {
          notices.push({ id: crypto.randomUUID(), role: "notice", body: `${data.human} from the team joined the chat` });
        } else if (!data.human && previous) {
          notices.push({ id: crypto.randomUUID(), role: "notice", body: "You're back with the virtual assistant" });
        }
        const incoming: Message[] = fresh.map((m) => ({
          id: m.id,
          role: m.sender_type === "owner" ? "human" : "ai",
          body: m.body,
          senderName: m.sender_name ?? undefined,
        }));
        if (notices.length || incoming.length) {
          setMessages((prev) => [...prev, ...notices, ...incoming]);
        }
      } catch {
        // A missed check is retried on the next tick; nothing to show the customer.
      }
    }
    void check();
    const timer = setInterval(check, POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [open, businessId, conversationId]);

  useEffect(() => {
    if (open) {
      inputRef.current?.focus();
    }
  }, [open]);

  async function sendMessage(text: string) {
    if (!businessId) return;

    setMessages((prev) => [
      ...prev,
      { id: crypto.randomUUID(), role: "user", body: text },
    ]);
    setInput("");

    setLoading(true);
    try {
      const res = await fetch(`${API_BASE}/api/v1/chat/message`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          business_id: businessId,
          message: text,
          conversation_id: conversationId,
        }),
      });
      if (!res.ok) throw new Error(`API error ${res.status}`);
      const data = (await res.json()) as {
        reply: string | null; // null while a person has taken over the chat
        conversation_id: string;
        message_ids: string[];
        human: string | null;
      };
      data.message_ids.forEach((id) => seenIds.current.add(id));
      setConversationId(data.conversation_id);
      saveConversation(businessId, data.conversation_id);
      if (data.reply !== null) {
        const reply = data.reply;
        setMessages((prev) => [...prev, { id: crypto.randomUUID(), role: "ai", body: reply }]);
      }
    } catch {
      setMessages((prev) => [
        ...prev,
        {
          id: crypto.randomUUID(),
          role: "ai",
          body: "Sorry, I'm having trouble connecting. Please try again.",
        },
      ]);
    } finally {
      setLoading(false);
      requestAnimationFrame(() => inputRef.current?.focus());
    }
  }

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    const trimmed = input.trim();
    if (!trimmed || loading) return;
    void sendMessage(trimmed);
    requestAnimationFrame(() => inputRef.current?.focus());
  }

  return (
    <div
      style={{
        position: "fixed",
        bottom: 0,
        right: 0,
        width: "100%",
        height: "100%",
        display: "flex",
        alignItems: "flex-end",
        justifyContent: "flex-end",
        pointerEvents: "none",
        fontFamily:
          "Inter, ui-sans-serif, system-ui, -apple-system, sans-serif",
      }}
    >
      {/* Expanded panel */}
      {open && (
        <div
          style={{
            position: "relative",
            pointerEvents: "auto",
            width: size.w,
            height: size.h,
            marginBottom: 80,
            marginRight: 20,
            background: "#f1f5f9",
            borderRadius: 16,
            boxShadow: "0 24px 64px rgba(15,23,42,0.18)",
            display: "flex",
            flexDirection: "column",
            overflow: "hidden",
            border: "1px solid #e7edf4",
          }}
        >
          {/* Top-left resize handle (panel is anchored bottom-right). */}
          <div
            onMouseDown={onResizeStart}
            onTouchStart={onResizeStart}
            title="Drag to resize"
            style={{
              position: "absolute",
              top: 0,
              left: 0,
              width: 22,
              height: 22,
              zIndex: 2,
              cursor: "nwse-resize",
              touchAction: "none",
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
            }}
          >
            <svg
              width="12"
              height="12"
              viewBox="0 0 12 12"
              fill="none"
              stroke="rgba(255,255,255,0.65)"
              strokeWidth="1.5"
              strokeLinecap="round"
            >
              <line x1="11" y1="1" x2="1" y2="11" />
              <line x1="11" y1="5" x2="5" y2="11" />
            </svg>
          </div>

          {/* Header */}
          <div
            style={{
              background: "#143d92",
              padding: "14px 16px",
              display: "flex",
              alignItems: "center",
              gap: 10,
            }}
          >
            <div
              style={{
                width: 32,
                height: 32,
                borderRadius: "50%",
                background: "rgba(255,255,255,0.2)",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                flexShrink: 0,
              }}
            >
              <svg
                width="16"
                height="16"
                viewBox="0 0 24 24"
                fill="none"
                stroke="#f1f5f9"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
              >
                <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
              </svg>
            </div>
            <div style={{ flex: 1 }}>
              <div
                style={{ color: "#f1f5f9", fontWeight: 700, fontSize: 14, lineHeight: 1.2 }}
              >
                AI Receptionist
              </div>
              <div
                style={{ color: "rgba(255,255,255,0.7)", fontSize: 12, marginTop: 1 }}
              >
                Powered by Avansa · Typically replies instantly
              </div>
            </div>
            <button
              onClick={() => setOpen(false)}
              style={{
                background: "none",
                border: "none",
                color: "rgba(255,255,255,0.8)",
                cursor: "pointer",
                padding: 4,
                lineHeight: 1,
              }}
              aria-label="Close chat"
            >
              <svg
                width="18"
                height="18"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2.5"
                strokeLinecap="round"
              >
                <line x1="18" y1="6" x2="6" y2="18" />
                <line x1="6" y1="6" x2="18" y2="18" />
              </svg>
            </button>
          </div>

          {/* Messages */}
          <div
            style={{
              flex: 1,
              overflowY: "auto",
              padding: "16px 12px",
              display: "flex",
              flexDirection: "column",
              gap: 10,
              background: "#fff",
            }}
          >
            {messages.map((m) =>
              m.role === "notice" ? (
                <div
                  key={m.id}
                  style={{ textAlign: "center", fontSize: 12, color: "#64748b", padding: "2px 0" }}
                >
                  {m.body}
                </div>
              ) : (
              <div
                key={m.id}
                style={{
                  display: "flex",
                  flexDirection: "column",
                  alignItems: m.role === "user" ? "flex-end" : "flex-start",
                }}
              >
                {m.role === "human" && m.senderName && (
                  <div style={{ fontSize: 11, color: "#64748b", margin: "0 0 2px 4px" }}>{m.senderName}</div>
                )}
                <div
                  style={{
                    maxWidth: "80%",
                    padding: "9px 13px",
                    borderRadius: m.role === "user" ? "16px 16px 4px 16px" : "16px 16px 16px 4px",
                    background:
                      m.role === "user" ? "#143d92" : m.role === "human" ? "#dcfce7" : "#f1f5f9",
                    color: m.role === "user" ? "#f1f5f9" : "#0b1a36",
                    fontSize: 14,
                    lineHeight: 1.5,
                  }}
                >
                  {renderBody(m.body)}
                </div>
              </div>
              ),
            )}
            {loading && (
              <div style={{ display: "flex", justifyContent: "flex-start" }}>
                <div
                  style={{
                    padding: "10px 14px",
                    borderRadius: "16px 16px 16px 4px",
                    background: "#f1f5f9",
                    display: "flex",
                    gap: 4,
                    alignItems: "center",
                  }}
                >
                  {[0, 1, 2].map((i) => (
                    <div
                      key={i}
                      style={{
                        width: 6,
                        height: 6,
                        borderRadius: "50%",
                        background: "#94a3b8",
                        animation: `bounce 1.2s ${i * 0.2}s infinite`,
                      }}
                    />
                  ))}
                </div>
              </div>
            )}
            <div ref={bottomRef} />
          </div>

          {/* Input */}
          <form
            onSubmit={handleSubmit}
            style={{
              borderTop: "1px solid #e7edf4",
              padding: "10px 12px",
              display: "flex",
              gap: 8,
            }}
          >
            <input
              ref={inputRef}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              placeholder="Type a message…"
              style={{
                flex: 1,
                border: "1px solid #e7edf4",
                borderRadius: 8,
                padding: "8px 12px",
                fontSize: 14,
                outline: "none",
                fontFamily: "inherit",
                color: "#0b1a36",
              }}
            />
            <button
              type="submit"
              disabled={loading || !input.trim()}
              style={{
                background: "#143d92",
                border: "none",
                borderRadius: 8,
                padding: "8px 12px",
                cursor: "pointer",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                opacity: loading || !input.trim() ? 0.5 : 1,
              }}
              aria-label="Send"
            >
              <svg
                width="16"
                height="16"
                viewBox="0 0 24 24"
                fill="none"
                stroke="#f1f5f9"
                strokeWidth="2.5"
                strokeLinecap="round"
                strokeLinejoin="round"
              >
                <line x1="22" y1="2" x2="11" y2="13" />
                <polygon points="22 2 15 22 11 13 2 9 22 2" />
              </svg>
            </button>
          </form>
        </div>
      )}

      {/* Launcher bubble */}
      <button
        onClick={() => setOpen((v) => !v)}
        style={{
          pointerEvents: "auto",
          position: "fixed",
          bottom: 20,
          right: 20,
          width: 52,
          height: 52,
          borderRadius: "50%",
          background: "#143d92",
          border: "none",
          cursor: "pointer",
          boxShadow: "0 8px 24px rgba(20,61,146,0.4)",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          transition: "transform 0.15s",
        }}
        aria-label={open ? "Close chat" : "Open chat"}
      >
        {open ? (
          <svg
            width="20"
            height="20"
            viewBox="0 0 24 24"
            fill="none"
            stroke="#f1f5f9"
            strokeWidth="2.5"
            strokeLinecap="round"
          >
            <line x1="18" y1="6" x2="6" y2="18" />
            <line x1="6" y1="6" x2="18" y2="18" />
          </svg>
        ) : (
          <svg
            width="22"
            height="22"
            viewBox="0 0 24 24"
            fill="none"
            stroke="#f1f5f9"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
          >
            <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
          </svg>
        )}
      </button>

      <style>{`
        @keyframes bounce {
          0%, 80%, 100% { transform: translateY(0); }
          40% { transform: translateY(-6px); }
        }
      `}</style>
    </div>
  );
}

export default function WidgetPage() {
  return (
    <Suspense>
      <ChatWidget />
    </Suspense>
  );
}
