"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { cancelOrder, getOrder } from "@/lib/api";
import {
  CANCELLABLE_STATUSES,
  formatRupees,
  ORDER_STATUS_LABELS,
  TERMINAL_STATUSES,
} from "@/lib/constants";
import type { OrderResponse } from "@/lib/types";
import { OrderTimeline } from "./OrderTimeline";

const POLL_INTERVAL_MS = 4000;

interface OrderTrackingCardProps {
  token: string;
  orderId: string;
  initialStatus: string;
}

export function OrderTrackingCard({ token, orderId, initialStatus }: OrderTrackingCardProps) {
  const [order, setOrder] = useState<OrderResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState(false);

  const currentStatus = order?.status ?? initialStatus;
  const isTerminal = TERMINAL_STATUSES.has(currentStatus);

  useEffect(() => {
    let cancelled = false;
    let timerId: number | null = null;

    async function fetchLatest() {
      if (typeof document !== "undefined" && document.hidden) {
        return;
      }
      try {
        const latest = await getOrder(token, orderId);
        if (cancelled) return;
        setOrder(latest);
        setError(null);
      } catch (err) {
        if (cancelled) return;
        setError(err instanceof Error ? err.message : "Could not load order status.");
      }
    }

    function stopTimer() {
      if (timerId !== null) {
        window.clearInterval(timerId);
        timerId = null;
      }
    }

    function startTimer() {
      stopTimer();
      if (isTerminal) return;
      if (typeof document !== "undefined" && document.hidden) return;
      timerId = window.setInterval(() => {
        void fetchLatest();
      }, POLL_INTERVAL_MS);
    }

    void fetchLatest();
    startTimer();

    function onVisibilityChange() {
      if (document.hidden) {
        stopTimer();
      } else {
        void fetchLatest();
        startTimer();
      }
    }

    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      cancelled = true;
      stopTimer();
      document.removeEventListener("visibilitychange", onVisibilityChange);
    };
  }, [token, orderId, isTerminal]);

  async function handleCancel() {
    setCancelling(true);
    setError(null);
    try {
      const updated = await cancelOrder(token, orderId, "Cancelled by user from chat");
      setOrder(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not cancel order.");
    } finally {
      setCancelling(false);
    }
  }

  return (
    <div className="mt-3 rounded-xl border border-[var(--accent-border)] bg-[var(--accent-soft)]/50 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <p className="text-xs font-semibold uppercase tracking-wide text-[var(--accent)]">
            Order tracking
          </p>
          <p className="mt-0.5 font-mono text-xs text-[var(--muted)]">{orderId}</p>
        </div>
        <span className="rounded-full bg-white px-2.5 py-0.5 text-xs font-semibold text-[var(--ink)] ring-1 ring-[var(--border)]">
          {ORDER_STATUS_LABELS[currentStatus] ?? currentStatus}
        </span>
      </div>

      <div className="mt-4">
        <OrderTimeline status={currentStatus} />
      </div>

      {order ? (
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-[var(--accent-border)] pt-3 text-xs text-[var(--muted)]">
          <span>
            Total: <strong className="text-[var(--ink)]">{formatRupees(order.total_paise)}</strong>
            {order.eta_min > 0 && !isTerminal ? ` · ETA ${order.eta_min} min` : ""}
          </span>
          <Link
            href="/orders"
            className="font-medium text-[var(--accent)] underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-[var(--accent)]"
          >
            View order details
          </Link>
        </div>
      ) : null}

      {error ? (
        <p role="alert" className="mt-2 text-xs text-red-700">
          {error}
        </p>
      ) : null}

      {CANCELLABLE_STATUSES.has(currentStatus) ? (
        <div className="mt-3">
          <button
            type="button"
            onClick={() => void handleCancel()}
            disabled={cancelling}
            className="rounded-lg border border-red-300 bg-white px-3 py-1.5 text-xs font-semibold text-red-700 transition-colors hover:bg-red-50 disabled:cursor-not-allowed disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-red-600"
          >
            {cancelling ? "Cancelling..." : "Cancel order"}
          </button>
        </div>
      ) : null}
    </div>
  );
}
