import type { AllergenCode, CityName, DietType } from "./types";

export const DIETS: readonly DietType[] = ["veg", "jain", "eggetarian", "nonveg"];

export const DIET_LABELS: Record<DietType, string> = {
  veg: "Vegetarian",
  jain: "Jain",
  eggetarian: "Eggetarian",
  nonveg: "Non-veg",
};

export const ALLERGENS: readonly AllergenCode[] = [
  "dairy",
  "egg",
  "gluten",
  "peanut",
  "shellfish",
  "soy",
  "tree_nut",
];

export const ALLERGEN_LABELS: Record<AllergenCode, string> = {
  dairy: "Dairy",
  egg: "Egg",
  gluten: "Gluten",
  peanut: "Peanut",
  shellfish: "Shellfish",
  soy: "Soy",
  tree_nut: "Tree nut",
};

export const CITIES: readonly CityName[] = [
  "Bengaluru",
  "Mumbai",
  "Delhi",
  "Hyderabad",
  "Pune",
  "Chennai",
];

export const ORDER_TIMELINE_STEPS = [
  "PLACED",
  "ACCEPTED",
  "PREPARING",
  "OUT_FOR_DELIVERY",
  "DELIVERED",
] as const;

export const ORDER_STATUS_LABELS: Record<string, string> = {
  PLACED: "Placed",
  ACCEPTED: "Accepted",
  PREPARING: "Preparing",
  OUT_FOR_DELIVERY: "Out for delivery",
  DELIVERED: "Delivered",
  CANCELLED: "Cancelled",
};

export const CANCELLABLE_STATUSES = new Set(["PLACED", "ACCEPTED"]);
export const TERMINAL_STATUSES = new Set(["DELIVERED", "CANCELLED"]);
export const HIGH_VALUE_THRESHOLD_PAISE = 200_000;

export function formatRupees(paise: number): string {
  const safePaise = Number.isFinite(paise) ? Math.round(paise) : 0;
  const isNegative = safePaise < 0;
  const abs = Math.abs(safePaise);
  const rupees = Math.floor(abs / 100);
  const rem = abs % 100;
  const formattedWhole = rupees.toLocaleString("en-IN");
  const prefix = isNegative ? "-₹" : "₹";
  if (rem === 0) {
    return `${prefix}${formattedWhole}`;
  }
  return `${prefix}${formattedWhole}.${String(rem).padStart(2, "0")}`;
}

export function formatDateTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return iso;
  }
  return date.toLocaleString("en-IN", {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function shortJson(value: unknown, maxLen = 140): string {
  try {
    const raw = JSON.stringify(value);
    if (!raw) return "{}";
    return raw.length > maxLen ? `${raw.slice(0, maxLen - 1)}…` : raw;
  } catch {
    return "{}";
  }
}
