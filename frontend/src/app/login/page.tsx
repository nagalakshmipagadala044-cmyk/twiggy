"use client";

import { useEffect, useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { useAuth } from "@/components/AuthProvider";
import { createEvalToken, login, register } from "@/lib/api";
import { ALLERGEN_LABELS, ALLERGENS, CITIES, DIET_LABELS, DIETS } from "@/lib/constants";
import type { AllergenCode, CityName, DietType } from "@/lib/types";

type AuthTab = "login" | "register";

export default function LoginPage() {
  const router = useRouter();
  const { token, ready, loginWithToken } = useAuth();

  const [tab, setTab] = useState<AuthTab>("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [authSubmitting, setAuthSubmitting] = useState(false);
  const [authError, setAuthError] = useState<string | null>(null);

  const [demoDiet, setDemoDiet] = useState<DietType>("veg");
  const [demoAllergens, setDemoAllergens] = useState<AllergenCode[]>([]);
  const [demoCity, setDemoCity] = useState<CityName>("Bengaluru");
  const [demoBudget, setDemoBudget] = useState("");
  const [demoSubmitting, setDemoSubmitting] = useState(false);
  const [demoError, setDemoError] = useState<string | null>(null);

  useEffect(() => {
    if (ready && token) {
      router.replace("/chat");
    }
  }, [ready, token, router]);

  function toggleAllergen(code: AllergenCode) {
    setDemoAllergens((prev) =>
      prev.includes(code) ? prev.filter((item) => item !== code) : [...prev, code]
    );
  }

  async function handleAuthSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setAuthError(null);
    const trimmedEmail = email.trim();
    if (!trimmedEmail) {
      setAuthError("Please enter your email address.");
      return;
    }
    if (tab === "register" && password.length < 8) {
      setAuthError("Password must be at least 8 characters.");
      return;
    }

    setAuthSubmitting(true);
    try {
      if (tab === "register") {
        const res = await register(trimmedEmail, password);
        await loginWithToken(res.access_token, res.user);
        router.replace("/profile");
      } else {
        const res = await login(trimmedEmail, password);
        await loginWithToken(res.access_token, res.user);
        router.replace("/chat");
      }
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : "Authentication failed.");
    } finally {
      setAuthSubmitting(false);
    }
  }

  async function handleDemoSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setDemoError(null);

    let parsedBudget: number | null = null;
    if (demoBudget.trim()) {
      const value = Number(demoBudget.trim());
      if (!Number.isInteger(value) || value <= 0) {
        setDemoError("Budget must be a positive whole number in rupees.");
        return;
      }
      parsedBudget = value;
    }

    setDemoSubmitting(true);
    try {
      const res = await createEvalToken({
        diet: demoDiet,
        allergens: demoAllergens,
        city: demoCity,
        budget: parsedBudget,
      });
      await loginWithToken(res.token);
      router.replace("/chat");
    } catch (err) {
      setDemoError(err instanceof Error ? err.message : "Could not create demo session.");
    } finally {
      setDemoSubmitting(false);
    }
  }

  return (
    <div className="min-h-screen bg-[var(--surface)] px-4 py-10 sm:px-6">
      <div className="mx-auto max-w-4xl">
        <div className="mb-8 text-center">
          <div className="mx-auto mb-3 inline-flex h-11 w-11 items-center justify-center rounded-xl bg-[var(--accent)] text-lg font-extrabold text-white">
            G
          </div>
          <h1 className="text-2xl font-bold tracking-tight text-[var(--ink)] sm:text-3xl">
            Twiggy Genie
          </h1>
          <p className="mt-1 text-sm text-[var(--muted)]">
            Sign in to order with diet, allergen, and budget guardrails.
          </p>
        </div>

        <div className="grid grid-cols-1 gap-6 md:grid-cols-2">
          <section
            aria-label="Account sign in"
            className="rounded-2xl border border-[var(--border)] bg-white p-6 shadow-sm"
          >
            <div
              role="tablist"
              aria-label="Authentication mode"
              className="mb-5 grid grid-cols-2 gap-1 rounded-xl bg-[var(--surface)] p-1"
            >
              {(["login", "register"] as const).map((item) => {
                const selected = tab === item;
                return (
                  <button
                    key={item}
                    type="button"
                    role="tab"
                    aria-selected={selected}
                    onClick={() => {
                      setTab(item);
                      setAuthError(null);
                    }}
                    className={`rounded-lg px-3 py-2 text-sm font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)] ${
                      selected
                        ? "bg-white text-[var(--ink)] shadow-sm"
                        : "text-[var(--muted)] hover:text-[var(--ink)]"
                    }`}
                  >
                    {item === "login" ? "Login" : "Register"}
                  </button>
                );
              })}
            </div>

            <form onSubmit={(e) => void handleAuthSubmit(e)} className="space-y-4" noValidate>
              <div>
                <label
                  htmlFor="auth-email"
                  className="mb-1 block text-sm font-medium text-[var(--ink)]"
                >
                  Email
                </label>
                <input
                  id="auth-email"
                  type="email"
                  autoComplete="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="you@example.com"
                  className="w-full rounded-lg border border-[var(--border)] bg-white px-3 py-2 text-sm text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-soft)]"
                />
              </div>

              <div>
                <label
                  htmlFor="auth-password"
                  className="mb-1 block text-sm font-medium text-[var(--ink)]"
                >
                  Password
                </label>
                <input
                  id="auth-password"
                  type="password"
                  autoComplete={tab === "register" ? "new-password" : "current-password"}
                  required
                  minLength={tab === "register" ? 8 : 1}
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder={tab === "register" ? "Minimum 8 characters" : "Enter password"}
                  className="w-full rounded-lg border border-[var(--border)] bg-white px-3 py-2 text-sm text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-soft)]"
                />
              </div>

              {authError ? (
                <p
                  role="alert"
                  className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800"
                >
                  {authError}
                </p>
              ) : null}

              <button
                type="submit"
                disabled={authSubmitting}
                className="w-full rounded-lg bg-[var(--accent)] px-4 py-2.5 text-sm font-semibold text-white transition-opacity hover:opacity-95 disabled:cursor-not-allowed disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)]"
              >
                {authSubmitting
                  ? tab === "register"
                    ? "Creating account..."
                    : "Signing in..."
                  : tab === "register"
                    ? "Create account"
                    : "Sign in"}
              </button>
            </form>
          </section>

          <section
            aria-label="Try a demo user"
            className="rounded-2xl border border-[var(--border)] bg-white p-6 shadow-sm"
          >
            <h2 className="text-base font-semibold text-[var(--ink)]">Try a demo user</h2>
            <p className="mt-1 text-xs text-[var(--muted)]">
              Creates a fresh sandbox account with the profile below via eval token.
            </p>

            <form onSubmit={(e) => void handleDemoSubmit(e)} className="mt-4 space-y-4" noValidate>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <label
                    htmlFor="demo-diet"
                    className="mb-1 block text-sm font-medium text-[var(--ink)]"
                  >
                    Diet
                  </label>
                  <select
                    id="demo-diet"
                    value={demoDiet}
                    onChange={(e) => setDemoDiet(e.target.value as DietType)}
                    className="w-full rounded-lg border border-[var(--border)] bg-white px-3 py-2 text-sm text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-soft)]"
                  >
                    {DIETS.map((diet) => (
                      <option key={diet} value={diet}>
                        {DIET_LABELS[diet]}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <label
                    htmlFor="demo-city"
                    className="mb-1 block text-sm font-medium text-[var(--ink)]"
                  >
                    City
                  </label>
                  <select
                    id="demo-city"
                    value={demoCity}
                    onChange={(e) => setDemoCity(e.target.value as CityName)}
                    className="w-full rounded-lg border border-[var(--border)] bg-white px-3 py-2 text-sm text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-soft)]"
                  >
                    {CITIES.map((city) => (
                      <option key={city} value={city}>
                        {city}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <fieldset>
                <legend className="mb-1.5 text-sm font-medium text-[var(--ink)]">Allergens</legend>
                <div className="flex flex-wrap gap-2">
                  {ALLERGENS.map((code) => {
                    const checked = demoAllergens.includes(code);
                    return (
                      <label
                        key={code}
                        className={`inline-flex cursor-pointer items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-colors ${
                          checked
                            ? "border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)]"
                            : "border-[var(--border)] bg-white text-[var(--ink)] hover:bg-[var(--surface)]"
                        }`}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          onChange={() => toggleAllergen(code)}
                          className="accent-[var(--accent)]"
                        />
                        {ALLERGEN_LABELS[code]}
                      </label>
                    );
                  })}
                </div>
              </fieldset>

              <div>
                <label
                  htmlFor="demo-budget"
                  className="mb-1 block text-sm font-medium text-[var(--ink)]"
                >
                  Budget (₹, optional)
                </label>
                <input
                  id="demo-budget"
                  type="number"
                  inputMode="numeric"
                  min={1}
                  step={1}
                  value={demoBudget}
                  onChange={(e) => setDemoBudget(e.target.value)}
                  placeholder="e.g. 500"
                  className="w-full rounded-lg border border-[var(--border)] bg-white px-3 py-2 text-sm text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-soft)]"
                />
              </div>

              {demoError ? (
                <p
                  role="alert"
                  className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800"
                >
                  {demoError}
                </p>
              ) : null}

              <button
                type="submit"
                disabled={demoSubmitting}
                className="w-full rounded-lg border border-[var(--accent)] bg-[var(--accent-soft)] px-4 py-2.5 text-sm font-semibold text-[var(--accent)] transition-colors hover:bg-[var(--accent)] hover:text-white disabled:cursor-not-allowed disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)]"
              >
                {demoSubmitting ? "Starting demo session..." : "Try demo user"}
              </button>
            </form>
          </section>
        </div>
      </div>
    </div>
  );
}
