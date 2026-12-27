"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { AppShell } from "@/components/AppShell";
import { useAuth } from "@/components/AuthProvider";
import { CartPanel } from "@/components/CartPanel";
import { MarkdownMessage } from "@/components/MarkdownMessage";
import { OrderTrackingCard } from "@/components/OrderTrackingCard";
import { getCart, sendChat } from "@/lib/api";
import { formatRupees, shortJson } from "@/lib/constants";
import type { CartResponse, GenieChatOrderRef, ToolTraceEntry } from "@/lib/types";

interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  trace?: ToolTraceEntry[];
  pendingConfirmation?: boolean;
  pendingTotalPaise?: number | null;
  order?: GenieChatOrderRef | null;
}

type MobileTab = "chat" | "cart";

function ChatContent() {
  const { token } = useAuth();

  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [chatError, setChatError] = useState<string | null>(null);

  const [cart, setCart] = useState<CartResponse | null>(null);
  const [cartLoading, setCartLoading] = useState(true);
  const [cartError, setCartError] = useState<string | null>(null);

  const [mobileTab, setMobileTab] = useState<MobileTab>("chat");
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const nextIdRef = useRef(1);

  const refreshCart = useCallback(async () => {
    if (!token) return;
    setCartError(null);
    try {
      const latest = await getCart(token);
      setCart(latest);
    } catch (err) {
      setCartError(err instanceof Error ? err.message : "Could not load cart.");
    } finally {
      setCartLoading(false);
    }
  }, [token]);

  useEffect(() => {
    if (!token) return;
    let cancelled = false;
    async function loadInitialCart() {
      try {
        const latest = await getCart(token as string);
        if (cancelled) return;
        setCart(latest);
        setCartError(null);
      } catch (err) {
        if (cancelled) return;
        setCartError(err instanceof Error ? err.message : "Could not load cart.");
      } finally {
        if (!cancelled) {
          setCartLoading(false);
        }
      }
    }
    void loadInitialCart();
    return () => {
      cancelled = true;
    };
  }, [token]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, sending]);

  const sendMessage = useCallback(
    async (text: string) => {
      if (!token || sending) return;
      const trimmed = text.trim();
      if (!trimmed) return;

      const userMsgId = `msg-${nextIdRef.current++}`;
      setMessages((prev) => [...prev, { id: userMsgId, role: "user", content: trimmed }]);
      setInput("");
      setChatError(null);
      setSending(true);

      try {
        const res = await sendChat(token, {
          message: trimmed,
          conversation_id: conversationId,
        });
        setConversationId(res.conversation_id);
        const assistantMsgId = `msg-${nextIdRef.current++}`;
        setMessages((prev) => [
          ...prev,
          {
            id: assistantMsgId,
            role: "assistant",
            content: res.reply,
            trace: res.trace,
            pendingConfirmation: res.pending_confirmation,
            pendingTotalPaise: res.pending_total_paise,
            order: res.order,
          },
        ]);
      } catch (err) {
        setChatError(err instanceof Error ? err.message : "Could not send message.");
      } finally {
        setSending(false);
        void refreshCart();
      }
    },
    [token, sending, conversationId, refreshCart]
  );

  function handleFormSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void sendMessage(input);
  }

  const lastMessage = messages.length > 0 ? messages[messages.length - 1] : null;
  const showConfirmBar = Boolean(
    lastMessage && lastMessage.role === "assistant" && lastMessage.pendingConfirmation
  );
  const cartCount = cart ? cart.items.reduce((sum, item) => sum + item.quantity, 0) : 0;

  return (
    <div className="space-y-4">
      <div
        role="tablist"
        aria-label="Chat and cart view"
        className="grid grid-cols-2 gap-1 rounded-xl bg-white p-1 shadow-sm ring-1 ring-[var(--border)] lg:hidden"
      >
        <button
          type="button"
          role="tab"
          aria-selected={mobileTab === "chat"}
          onClick={() => setMobileTab("chat")}
          className={`rounded-lg px-3 py-2 text-sm font-medium focus-visible:outline-2 focus-visible:outline-[var(--accent)] ${
            mobileTab === "chat"
              ? "bg-[var(--accent-soft)] text-[var(--accent)]"
              : "text-[var(--muted)]"
          }`}
        >
          Chat
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={mobileTab === "cart"}
          onClick={() => setMobileTab("cart")}
          className={`rounded-lg px-3 py-2 text-sm font-medium focus-visible:outline-2 focus-visible:outline-[var(--accent)] ${
            mobileTab === "cart"
              ? "bg-[var(--accent-soft)] text-[var(--accent)]"
              : "text-[var(--muted)]"
          }`}
        >
          Cart{cartCount > 0 ? ` (${cartCount})` : ""}
        </button>
      </div>

      <div className="grid grid-cols-1 gap-5 lg:grid-cols-[minmax(0,1fr)_340px]">
        <section
          aria-label="Genie chat"
          className={`flex min-h-[calc(100vh-12rem)] flex-col rounded-2xl border border-[var(--border)] bg-white shadow-sm ${
            mobileTab === "cart" ? "hidden lg:flex" : "flex"
          }`}
        >
          <div className="border-b border-[var(--border)] px-4 py-3 sm:px-5">
            <h1 className="text-base font-semibold text-[var(--ink)]">Chat with Genie</h1>
            <p className="text-xs text-[var(--muted)]">
              Ask for dishes, adjust your cart, preview, and confirm orders.
            </p>
          </div>

          <div
            role="log"
            aria-live="polite"
            className="flex-1 space-y-4 overflow-y-auto px-4 py-4 sm:px-5"
          >
            {messages.length === 0 ? (
              <div className="rounded-xl border border-dashed border-[var(--border)] bg-[var(--surface)] px-4 py-8 text-center">
                <p className="text-sm font-medium text-[var(--ink)]">
                  What are you craving today?
                </p>
                <p className="mt-1 text-xs text-[var(--muted)]">
                  Try: &ldquo;Order something spicy under 300 that arrives in 30 minutes&rdquo;
                </p>
              </div>
            ) : null}

            {messages.map((msg) => (
              <div
                key={msg.id}
                className={`flex ${msg.role === "user" ? "justify-end" : "justify-start"}`}
              >
                <div
                  className={`max-w-[90%] rounded-2xl px-4 py-3 sm:max-w-[82%] ${
                    msg.role === "user"
                      ? "bg-[var(--accent)] text-sm text-white"
                      : "border border-[var(--border)] bg-[var(--surface)] text-[var(--ink)]"
                  }`}
                >
                  {msg.role === "user" ? (
                    <p className="whitespace-pre-wrap">{msg.content}</p>
                  ) : (
                    <>
                      <MarkdownMessage content={msg.content} />

                      {msg.trace && msg.trace.length > 0 ? (
                        <details className="mt-3 rounded-lg border border-[var(--border)] bg-white text-xs">
                          <summary className="cursor-pointer select-none px-3 py-2 font-medium text-[var(--muted)] hover:text-[var(--ink)] focus-visible:outline-2 focus-visible:outline-[var(--accent)]">
                            Tool calls ({msg.trace.length})
                          </summary>
                          <ul className="divide-y divide-[var(--border)] border-t border-[var(--border)]">
                            {msg.trace.map((entry, idx) => (
                              <li key={`${msg.id}-trace-${idx}`} className="space-y-1 px-3 py-2">
                                <div className="flex items-center justify-between gap-2">
                                  <span
                                    className={`font-mono font-semibold ${
                                      entry.is_error ? "text-red-700" : "text-[var(--ink)]"
                                    }`}
                                  >
                                    {entry.tool}
                                  </span>
                                  <span className="shrink-0 font-mono text-[var(--muted)]">
                                    {entry.latency_ms} ms
                                  </span>
                                </div>
                                <p className="break-all font-mono text-[var(--muted)]">
                                  {shortJson(entry.arguments)}
                                </p>
                                <p
                                  className={
                                    entry.is_error ? "text-red-700" : "text-[var(--ink)]"
                                  }
                                >
                                  {entry.result_summary}
                                </p>
                              </li>
                            ))}
                          </ul>
                        </details>
                      ) : null}

                      {msg.order && token ? (
                        <OrderTrackingCard
                          token={token}
                          orderId={msg.order.id}
                          initialStatus={msg.order.status}
                        />
                      ) : null}
                    </>
                  )}
                </div>
              </div>
            ))}

            {sending ? (
              <div className="flex justify-start">
                <p
                  role="status"
                  className="rounded-2xl border border-[var(--border)] bg-[var(--surface)] px-4 py-2.5 text-sm text-[var(--muted)]"
                >
                  Genie is working...
                </p>
              </div>
            ) : null}

            <div ref={bottomRef} />
          </div>

          {showConfirmBar && lastMessage ? (
            <div className="border-t border-[var(--accent-border)] bg-[var(--accent-soft)] px-4 py-3 sm:px-5">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <p className="text-sm font-medium text-[var(--ink)]">
                  Ready to place this order?
                  {lastMessage.pendingTotalPaise !== null &&
                  lastMessage.pendingTotalPaise !== undefined ? (
                    <span className="ml-1.5 font-bold text-[var(--accent)]">
                      {formatRupees(lastMessage.pendingTotalPaise)}
                    </span>
                  ) : null}
                </p>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    disabled={sending || !showConfirmBar}
                    onClick={() => void sendMessage("yes")}
                    className="rounded-lg bg-[var(--accent)] px-3.5 py-1.5 text-sm font-semibold text-white hover:opacity-95 disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)]"
                  >
                    Confirm order
                  </button>
                  <button
                    type="button"
                    disabled={sending || !showConfirmBar}
                    onClick={() => void sendMessage("no")}
                    className="rounded-lg border border-[var(--border)] bg-white px-3.5 py-1.5 text-sm font-medium text-[var(--ink)] hover:bg-[var(--surface)] disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)]"
                  >
                    Not yet
                  </button>
                </div>
              </div>
            </div>
          ) : null}

          {chatError ? (
            <p
              role="alert"
              className="mx-4 mt-3 rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800 sm:mx-5"
            >
              {chatError}
            </p>
          ) : null}

          <form
            onSubmit={handleFormSubmit}
            className="flex items-center gap-2 border-t border-[var(--border)] p-3 sm:p-4"
          >
            <label htmlFor="chat-input" className="sr-only">
              Message Genie
            </label>
            <input
              id="chat-input"
              type="text"
              value={input}
              onChange={(e) => setInput(e.target.value)}
              disabled={sending}
              placeholder="Ask Genie for a meal..."
              className="min-w-0 flex-1 rounded-xl border border-[var(--border)] bg-white px-3.5 py-2.5 text-sm text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-soft)] disabled:bg-[var(--surface)]"
            />
            <button
              type="submit"
              disabled={sending || !input.trim()}
              className="shrink-0 rounded-xl bg-[var(--accent)] px-4 py-2.5 text-sm font-semibold text-white transition-opacity hover:opacity-95 disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)]"
            >
              Send
            </button>
          </form>
        </section>

        <aside className={mobileTab === "chat" ? "hidden lg:block" : "block"}>
          <div className="lg:sticky lg:top-20">
            <CartPanel
              cart={cart}
              loading={cartLoading}
              error={cartError}
              onRetry={() => void refreshCart()}
            />
          </div>
        </aside>
      </div>
    </div>
  );
}

export default function ChatPage() {
  return (
    <AppShell>
      <ChatContent />
    </AppShell>
  );
}
