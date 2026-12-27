"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { AppShell } from "@/components/AppShell";
import { useAuth } from "@/components/AuthProvider";
import { OrderTimeline } from "@/components/OrderTimeline";
import { cancelOrder, listOrders } from "@/lib/api";
import {
  CANCELLABLE_STATUSES,
  formatDateTime,
  formatRupees,
  ORDER_STATUS_LABELS,
} from "@/lib/constants";
import type { OrderResponse } from "@/lib/types";

function OrdersContent() {
  const { token } = useAuth();

  const [orders, setOrders] = useState<OrderResponse[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [cancellingId, setCancellingId] = useState<string | null>(null);

  const loadOrders = useCallback(async () => {
    if (!token) return;
    setLoading(true);
    setError(null);
    try {
      const data = await listOrders(token);
      setOrders(data);
      setSelectedId((prev) =>
        prev && data.some((order) => order.order_id === prev)
          ? prev
          : data[0]?.order_id ?? null
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load orders.");
    } finally {
      setLoading(false);
    }
  }, [token]);

  useEffect(() => {
    if (!token) return;
    let cancelled = false;
    async function loadInitialOrders() {
      try {
        const data = await listOrders(token as string);
        if (cancelled) return;
        setOrders(data);
        setSelectedId((prev) =>
          prev && data.some((order) => order.order_id === prev)
            ? prev
            : data[0]?.order_id ?? null
        );
        setError(null);
      } catch (err) {
        if (cancelled) return;
        setError(err instanceof Error ? err.message : "Could not load orders.");
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    }
    void loadInitialOrders();
    return () => {
      cancelled = true;
    };
  }, [token]);

  async function handleCancel(orderId: string) {
    if (!token) return;
    setError(null);
    setCancellingId(orderId);
    try {
      const updated = await cancelOrder(token, orderId, "Cancelled by user");
      setOrders((prev) =>
        prev.map((order) => (order.order_id === orderId ? updated : order))
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not cancel order.");
    } finally {
      setCancellingId(null);
    }
  }

  const selected = orders.find((order) => order.order_id === selectedId) ?? null;

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-bold text-[var(--ink)]">Orders</h1>
          <p className="mt-1 text-sm text-[var(--muted)]">
            View past orders and inspect their status timeline.
          </p>
        </div>
        <button
          type="button"
          onClick={() => void loadOrders()}
          disabled={loading}
          className="rounded-lg border border-[var(--border)] bg-white px-3 py-1.5 text-sm font-medium text-[var(--ink)] hover:bg-[var(--surface)] disabled:cursor-not-allowed disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)]"
        >
          Refresh
        </button>
      </div>

      {error ? (
        <div role="alert" className="rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-800">
          <p>{error}</p>
        </div>
      ) : null}

      {loading ? (
        <p role="status" className="rounded-2xl border border-[var(--border)] bg-white p-6 text-sm text-[var(--muted)]">
          Loading orders...
        </p>
      ) : null}

      {!loading && orders.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-[var(--border)] bg-white p-8 text-center">
          <p className="text-sm font-medium text-[var(--ink)]">No orders yet</p>
          <p className="mt-1 text-xs text-[var(--muted)]">
            Place your first order by chatting with Genie.
          </p>
          <Link
            href="/chat"
            className="mt-4 inline-flex rounded-lg bg-[var(--accent)] px-4 py-2 text-sm font-semibold text-white hover:opacity-95 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)]"
          >
            Go to chat
          </Link>
        </div>
      ) : null}

      {!loading && orders.length > 0 ? (
        <div className="grid grid-cols-1 gap-5 lg:grid-cols-[320px_minmax(0,1fr)]">
          <section
            aria-label="Order history"
            className="overflow-hidden rounded-2xl border border-[var(--border)] bg-white shadow-sm"
          >
            <ul className="divide-y divide-[var(--border)]">
              {orders.map((order) => {
                const isSelected = order.order_id === selectedId;
                const latestAt = order.history[order.history.length - 1]?.at;
                return (
                  <li key={order.order_id}>
                    <button
                      type="button"
                      onClick={() => setSelectedId(order.order_id)}
                      aria-current={isSelected ? "true" : undefined}
                      className={`w-full px-4 py-3.5 text-left transition-colors focus-visible:outline-2 focus-visible:outline-inset focus-visible:outline-[var(--accent)] ${
                        isSelected
                          ? "bg-[var(--accent-soft)]"
                          : "hover:bg-[var(--surface)]"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate font-mono text-xs font-semibold text-[var(--ink)]">
                          {order.order_id.slice(0, 8)}…
                        </span>
                        <span className="rounded-full bg-white px-2 py-0.5 text-xs font-medium text-[var(--ink)] ring-1 ring-[var(--border)]">
                          {ORDER_STATUS_LABELS[order.status] ?? order.status}
                        </span>
                      </div>
                      <div className="mt-1.5 flex items-center justify-between text-xs text-[var(--muted)]">
                        <span>
                          {order.items.reduce((sum, item) => sum + item.quantity, 0)} items
                        </span>
                        <span className="font-semibold text-[var(--ink)]">
                          {formatRupees(order.total_paise)}
                        </span>
                      </div>
                      {latestAt ? (
                        <p className="mt-1 text-xs text-[var(--muted)]">
                          {formatDateTime(latestAt)}
                        </p>
                      ) : null}
                    </button>
                  </li>
                );
              })}
            </ul>
          </section>

          <section
            aria-label="Order details"
            className="rounded-2xl border border-[var(--border)] bg-white p-6 shadow-sm"
          >
            {!selected ? (
              <p className="text-sm text-[var(--muted)]">Select an order to view details.</p>
            ) : (
              <div className="space-y-5">
                <div className="flex flex-wrap items-start justify-between gap-3 border-b border-[var(--border)] pb-4">
                  <div>
                    <p className="text-xs font-semibold uppercase tracking-wide text-[var(--muted)]">
                      Order ID
                    </p>
                    <h2 className="mt-0.5 break-all font-mono text-sm font-semibold text-[var(--ink)]">
                      {selected.order_id}
                    </h2>
                  </div>
                  <span className="rounded-full bg-[var(--accent-soft)] px-3 py-1 text-xs font-semibold text-[var(--accent)]">
                    {ORDER_STATUS_LABELS[selected.status] ?? selected.status}
                  </span>
                </div>

                <div>
                  <h3 className="mb-3 text-sm font-semibold text-[var(--ink)]">Status timeline</h3>
                  <OrderTimeline status={selected.status} />
                </div>

                <div>
                  <h3 className="mb-2 text-sm font-semibold text-[var(--ink)]">Items</h3>
                  <ul className="divide-y divide-[var(--border)] rounded-xl border border-[var(--border)]">
                    {selected.items.map((item) => (
                      <li
                        key={item.dish_id}
                        className="flex items-center justify-between gap-3 px-4 py-2.5 text-sm"
                      >
                        <span>
                          {item.quantity} × {item.name}
                        </span>
                        <span className="font-semibold">
                          {formatRupees(item.line_total_paise)}
                        </span>
                      </li>
                    ))}
                  </ul>
                  <div className="mt-3 flex items-center justify-between text-sm font-semibold">
                    <span>Total</span>
                    <span>{formatRupees(selected.total_paise)}</span>
                  </div>
                  {selected.eta_min > 0 &&
                  selected.status !== "DELIVERED" &&
                  selected.status !== "CANCELLED" ? (
                    <p className="mt-1 text-xs text-[var(--muted)]">
                      Estimated delivery: {selected.eta_min} min remaining
                    </p>
                  ) : null}
                </div>

                {selected.history.length > 0 ? (
                  <div>
                    <h3 className="mb-2 text-sm font-semibold text-[var(--ink)]">History</h3>
                    <ul className="space-y-1.5 text-xs text-[var(--muted)]">
                      {selected.history.map((entry, idx) => (
                        <li key={`${entry.to_status}-${entry.at}-${idx}`} className="flex flex-wrap justify-between gap-2">
                          <span className="font-medium text-[var(--ink)]">
                            {ORDER_STATUS_LABELS[entry.to_status] ?? entry.to_status}
                          </span>
                          <span>{formatDateTime(entry.at)}</span>
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}

                {CANCELLABLE_STATUSES.has(selected.status) ? (
                  <div className="border-t border-[var(--border)] pt-4">
                    <button
                      type="button"
                      onClick={() => void handleCancel(selected.order_id)}
                      disabled={cancellingId === selected.order_id}
                      className="rounded-lg border border-red-300 bg-white px-4 py-2 text-sm font-semibold text-red-700 hover:bg-red-50 disabled:cursor-not-allowed disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-red-600"
                    >
                      {cancellingId === selected.order_id ? "Cancelling..." : "Cancel order"}
                    </button>
                  </div>
                ) : null}
              </div>
            )}
          </section>
        </div>
      ) : null}
    </div>
  );
}

export default function OrdersPage() {
  return (
    <AppShell>
      <OrdersContent />
    </AppShell>
  );
}
