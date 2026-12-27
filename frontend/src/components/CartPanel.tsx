"use client";

import { formatRupees, HIGH_VALUE_THRESHOLD_PAISE } from "@/lib/constants";
import type { CartResponse } from "@/lib/types";

interface CartPanelProps {
  cart: CartResponse | null;
  loading: boolean;
  error: string | null;
  onRetry: () => void;
}

export function CartPanel({ cart, loading, error, onRetry }: CartPanelProps) {
  const hasItems = Boolean(cart && cart.items.length > 0);
  const isHighValue = Boolean(
    cart && (cart.needs_high_value_ack || cart.total_paise > HIGH_VALUE_THRESHOLD_PAISE)
  );

  return (
    <section
      aria-label="Live cart"
      className="flex flex-col rounded-2xl border border-[var(--border)] bg-white p-4 shadow-sm"
    >
      <div className="flex items-center justify-between border-b border-[var(--border)] pb-3">
        <div>
          <h2 className="text-sm font-semibold text-[var(--ink)]">Your cart</h2>
          <p className="text-xs text-[var(--muted)]">Updated live from Genie (read-only)</p>
        </div>
        {hasItems && cart ? (
          <span className="rounded-full bg-[var(--accent-soft)] px-2.5 py-0.5 text-xs font-semibold text-[var(--accent)]">
            {cart.items.reduce((sum, item) => sum + item.quantity, 0)} items
          </span>
        ) : null}
      </div>

      {loading && !cart ? (
        <p role="status" className="py-8 text-center text-sm text-[var(--muted)]">
          Loading cart...
        </p>
      ) : null}

      {error ? (
        <div role="alert" className="mt-3 rounded-lg border border-red-200 bg-red-50 p-3 text-xs text-red-800">
          <p>{error}</p>
          <button
            type="button"
            onClick={onRetry}
            className="mt-2 font-semibold underline underline-offset-2 focus-visible:outline-2 focus-visible:outline-[var(--accent)]"
          >
            Retry
          </button>
        </div>
      ) : null}

      {!loading && !error && !hasItems ? (
        <div className="py-8 text-center">
          <p className="text-sm font-medium text-[var(--ink)]">Your cart is empty</p>
          <p className="mt-1 text-xs text-[var(--muted)]">
            Ask Genie for a meal and matching dishes will appear here.
          </p>
        </div>
      ) : null}

      {hasItems && cart ? (
        <div className="mt-3 space-y-3">
          {cart.restaurant_name ? (
            <p className="text-xs font-semibold uppercase tracking-wide text-[var(--muted)]">
              {cart.restaurant_name}
            </p>
          ) : null}

          <ul className="divide-y divide-[var(--border)]">
            {cart.items.map((item) => (
              <li key={item.dish_id} className="flex items-start justify-between gap-3 py-2.5">
                <div className="min-w-0">
                  <p className="text-sm font-medium text-[var(--ink)]">{item.name}</p>
                  <p className="mt-0.5 text-xs text-[var(--muted)]">
                    Qty {item.quantity} × {formatRupees(item.unit_price_paise)}
                  </p>
                </div>
                <p className="shrink-0 text-sm font-semibold text-[var(--ink)]">
                  {formatRupees(item.line_total_paise)}
                </p>
              </li>
            ))}
          </ul>

          {cart.warnings.length > 0 ? (
            <div
              role="alert"
              className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900"
            >
              <p className="font-semibold">Cart warnings</p>
              <ul className="mt-1 list-disc space-y-1 pl-4">
                {cart.warnings.map((w, idx) => (
                  <li key={`${w.reason}-${w.dish_id ?? idx}`}>
                    <span className="font-medium">{w.reason}:</span> {w.detail}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          {isHighValue ? (
            <div className="rounded-lg border border-[var(--accent-border)] bg-[var(--accent-soft)] p-3 text-xs text-[var(--ink)]">
              Total is above {formatRupees(HIGH_VALUE_THRESHOLD_PAISE)}. Genie will ask you to
              confirm the exact amount before placing the order.
            </div>
          ) : null}

          <div className="border-t border-[var(--border)] pt-3 text-sm">
            <div className="flex items-center justify-between font-semibold">
              <span>Total</span>
              <span>{formatRupees(cart.total_paise)}</span>
            </div>
            {cart.eta_min !== null ? (
              <p className="mt-1 text-xs text-[var(--muted)]">
                Estimated delivery: {cart.eta_min} min
              </p>
            ) : null}
          </div>
        </div>
      ) : null}
    </section>
  );
}
