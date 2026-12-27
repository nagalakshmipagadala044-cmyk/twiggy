import { ORDER_STATUS_LABELS, ORDER_TIMELINE_STEPS } from "@/lib/constants";

export function OrderTimeline({ status }: { status: string }) {
  if (status === "CANCELLED") {
    return (
      <div
        role="status"
        className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-sm font-medium text-red-800"
      >
        Order cancelled
      </div>
    );
  }

  const currentIndex = ORDER_TIMELINE_STEPS.indexOf(
    status as (typeof ORDER_TIMELINE_STEPS)[number]
  );

  return (
    <ol aria-label="Order status timeline" className="grid grid-cols-1 gap-2 sm:grid-cols-5">
      {ORDER_TIMELINE_STEPS.map((step, idx) => {
        const done = currentIndex >= 0 && idx < currentIndex;
        const current = idx === currentIndex;
        return (
          <li
            key={step}
            aria-current={current ? "step" : undefined}
            className="flex items-center gap-2 sm:flex-col sm:items-start sm:gap-1.5"
          >
            <div className="flex w-full items-center gap-2">
              <span
                aria-hidden="true"
                className={`inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-full border text-xs font-semibold ${
                  current
                    ? "border-[var(--accent)] bg-[var(--accent)] text-white"
                    : done
                      ? "border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)]"
                      : "border-[var(--border)] bg-white text-[var(--muted)]"
                }`}
              >
                {done ? "✓" : idx + 1}
              </span>
              {idx < ORDER_TIMELINE_STEPS.length - 1 ? (
                <span
                  aria-hidden="true"
                  className={`hidden h-0.5 flex-1 sm:block ${
                    done ? "bg-[var(--accent)]" : "bg-[var(--border)]"
                  }`}
                />
              ) : null}
            </div>
            <span
              className={`text-xs ${
                current
                  ? "font-semibold text-[var(--accent)]"
                  : done
                    ? "font-medium text-[var(--ink)]"
                    : "text-[var(--muted)]"
              }`}
            >
              {ORDER_STATUS_LABELS[step] ?? step}
            </span>
          </li>
        );
      })}
    </ol>
  );
}
