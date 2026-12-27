"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { AppShell } from "@/components/AppShell";
import { useAuth } from "@/components/AuthProvider";
import {
  ApiError,
  createAddress,
  deleteAddress,
  getProfile,
  listAddresses,
  putProfile,
} from "@/lib/api";
import { ALLERGEN_LABELS, ALLERGENS, CITIES, DIET_LABELS, DIETS } from "@/lib/constants";
import type { AddressResponse, AllergenCode, CityName, DietType } from "@/lib/types";

function ProfileContent() {
  const { token } = useAuth();

  const [diet, setDiet] = useState<DietType>("veg");
  const [allergens, setAllergens] = useState<AllergenCode[]>([]);
  const [city, setCity] = useState<CityName>("Bengaluru");
  const [budget, setBudget] = useState("");
  const [profileMissing, setProfileMissing] = useState(false);

  const [addresses, setAddresses] = useState<AddressResponse[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [savingProfile, setSavingProfile] = useState(false);
  const [profileMessage, setProfileMessage] = useState<string | null>(null);
  const [profileError, setProfileError] = useState<string | null>(null);

  const [addrCity, setAddrCity] = useState<CityName>("Bengaluru");
  const [addrLat, setAddrLat] = useState("");
  const [addrLng, setAddrLng] = useState("");
  const [addrDefault, setAddrDefault] = useState(false);
  const [addingAddress, setAddingAddress] = useState(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [addressError, setAddressError] = useState<string | null>(null);

  const applyLoadedData = useCallback(
    (
      profileRes: PromiseSettledResult<Awaited<ReturnType<typeof getProfile>>>,
      addressesRes: PromiseSettledResult<Awaited<ReturnType<typeof listAddresses>>>
    ) => {
      let nextError: string | null = null;

      if (profileRes.status === "fulfilled") {
        setDiet(profileRes.value.diet);
        setAllergens(profileRes.value.allergens);
        setCity(profileRes.value.city);
        setAddrCity(profileRes.value.city);
        setBudget(profileRes.value.budget !== null ? String(profileRes.value.budget) : "");
        setProfileMissing(false);
      } else if (profileRes.reason instanceof ApiError && profileRes.reason.status === 404) {
        setProfileMissing(true);
      } else {
        nextError =
          profileRes.reason instanceof Error
            ? profileRes.reason.message
            : "Could not load profile.";
      }

      if (addressesRes.status === "fulfilled") {
        setAddresses(addressesRes.value);
      } else if (!nextError) {
        nextError =
          addressesRes.reason instanceof Error
            ? addressesRes.reason.message
            : "Could not load addresses.";
      }

      setLoadError(nextError);
    },
    []
  );

  const loadData = useCallback(async () => {
    if (!token) return;
    setLoading(true);
    setLoadError(null);
    try {
      const [profileRes, addressesRes] = await Promise.allSettled([
        getProfile(token),
        listAddresses(token),
      ]);
      applyLoadedData(profileRes, addressesRes);
    } finally {
      setLoading(false);
    }
  }, [token, applyLoadedData]);

  useEffect(() => {
    if (!token) return;
    let cancelled = false;
    async function loadInitialData() {
      try {
        const [profileRes, addressesRes] = await Promise.allSettled([
          getProfile(token as string),
          listAddresses(token as string),
        ]);
        if (cancelled) return;
        applyLoadedData(profileRes, addressesRes);
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    }
    void loadInitialData();
    return () => {
      cancelled = true;
    };
  }, [token, applyLoadedData]);

  function toggleAllergen(code: AllergenCode) {
    setAllergens((prev) =>
      prev.includes(code) ? prev.filter((item) => item !== code) : [...prev, code]
    );
  }

  async function handleSaveProfile(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!token) return;
    setProfileError(null);
    setProfileMessage(null);

    let parsedBudget: number | null = null;
    if (budget.trim()) {
      const num = Number(budget.trim());
      if (!Number.isInteger(num) || num <= 0) {
        setProfileError("Budget must be a positive whole number in rupees.");
        return;
      }
      parsedBudget = num;
    }

    setSavingProfile(true);
    try {
      const saved = await putProfile(token, {
        diet,
        allergens,
        city,
        budget: parsedBudget,
      });
      setDiet(saved.diet);
      setAllergens(saved.allergens);
      setCity(saved.city);
      setBudget(saved.budget !== null ? String(saved.budget) : "");
      setProfileMissing(false);
      setProfileMessage("Profile saved.");
    } catch (err) {
      setProfileError(err instanceof Error ? err.message : "Could not save profile.");
    } finally {
      setSavingProfile(false);
    }
  }

  async function handleAddAddress(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!token) return;
    setAddressError(null);

    const lat = Number(addrLat);
    const lng = Number(addrLng);
    if (!addrLat.trim() || !Number.isFinite(lat) || lat < -90 || lat > 90) {
      setAddressError("Latitude must be a number between -90 and 90.");
      return;
    }
    if (!addrLng.trim() || !Number.isFinite(lng) || lng < -180 || lng > 180) {
      setAddressError("Longitude must be a number between -180 and 180.");
      return;
    }

    setAddingAddress(true);
    try {
      await createAddress(token, {
        city: addrCity,
        lat,
        lng,
        is_default: addrDefault,
      });
      const updated = await listAddresses(token);
      setAddresses(updated);
      setAddrLat("");
      setAddrLng("");
      setAddrDefault(false);
    } catch (err) {
      setAddressError(err instanceof Error ? err.message : "Could not add address.");
    } finally {
      setAddingAddress(false);
    }
  }

  async function handleDeleteAddress(addressId: string) {
    if (!token) return;
    setAddressError(null);
    setDeletingId(addressId);
    try {
      await deleteAddress(token, addressId);
      setAddresses((prev) => prev.filter((item) => item.id !== addressId));
    } catch (err) {
      setAddressError(err instanceof Error ? err.message : "Could not delete address.");
    } finally {
      setDeletingId(null);
    }
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-bold text-[var(--ink)]">Profile &amp; addresses</h1>
        <p className="mt-1 text-sm text-[var(--muted)]">
          These preferences enforce diet, allergen, city, and budget rules across every order.
        </p>
      </div>

      {loading ? (
        <p role="status" className="rounded-2xl border border-[var(--border)] bg-white p-6 text-sm text-[var(--muted)]">
          Loading profile...
        </p>
      ) : null}

      {loadError ? (
        <div role="alert" className="rounded-xl border border-red-200 bg-red-50 p-4 text-sm text-red-800">
          <p>{loadError}</p>
          <button
            type="button"
            onClick={() => void loadData()}
            className="mt-2 font-semibold underline underline-offset-2"
          >
            Retry
          </button>
        </div>
      ) : null}

      {!loading ? (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <section
            aria-label="Dietary profile"
            className="rounded-2xl border border-[var(--border)] bg-white p-6 shadow-sm"
          >
            <h2 className="text-base font-semibold text-[var(--ink)]">Dietary profile</h2>
            {profileMissing ? (
              <p className="mt-1 text-xs text-[var(--accent)]">
                Complete and save your profile before chatting with Genie.
              </p>
            ) : null}

            <form onSubmit={(e) => void handleSaveProfile(e)} className="mt-4 space-y-4" noValidate>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div>
                  <label
                    htmlFor="profile-diet"
                    className="mb-1 block text-sm font-medium text-[var(--ink)]"
                  >
                    Diet
                  </label>
                  <select
                    id="profile-diet"
                    value={diet}
                    onChange={(e) => setDiet(e.target.value as DietType)}
                    className="w-full rounded-lg border border-[var(--border)] bg-white px-3 py-2 text-sm text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-soft)]"
                  >
                    {DIETS.map((item) => (
                      <option key={item} value={item}>
                        {DIET_LABELS[item]}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <label
                    htmlFor="profile-city"
                    className="mb-1 block text-sm font-medium text-[var(--ink)]"
                  >
                    City
                  </label>
                  <select
                    id="profile-city"
                    value={city}
                    onChange={(e) => setCity(e.target.value as CityName)}
                    className="w-full rounded-lg border border-[var(--border)] bg-white px-3 py-2 text-sm text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-soft)]"
                  >
                    {CITIES.map((item) => (
                      <option key={item} value={item}>
                        {item}
                      </option>
                    ))}
                  </select>
                </div>
              </div>

              <fieldset>
                <legend className="mb-1.5 text-sm font-medium text-[var(--ink)]">Allergens</legend>
                <div className="flex flex-wrap gap-2">
                  {ALLERGENS.map((code) => {
                    const checked = allergens.includes(code);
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
                  htmlFor="profile-budget"
                  className="mb-1 block text-sm font-medium text-[var(--ink)]"
                >
                  Budget (₹, optional)
                </label>
                <input
                  id="profile-budget"
                  type="number"
                  inputMode="numeric"
                  min={1}
                  step={1}
                  value={budget}
                  onChange={(e) => setBudget(e.target.value)}
                  placeholder="No limit"
                  className="w-full rounded-lg border border-[var(--border)] bg-white px-3 py-2 text-sm text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-soft)]"
                />
              </div>

              {profileError ? (
                <p role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800">
                  {profileError}
                </p>
              ) : null}

              {profileMessage ? (
                <p role="status" className="rounded-lg border border-green-200 bg-green-50 px-3 py-2 text-xs text-green-800">
                  {profileMessage}
                </p>
              ) : null}

              <button
                type="submit"
                disabled={savingProfile}
                className="rounded-lg bg-[var(--accent)] px-4 py-2 text-sm font-semibold text-white transition-opacity hover:opacity-95 disabled:cursor-not-allowed disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)]"
              >
                {savingProfile ? "Saving..." : "Save profile"}
              </button>
            </form>
          </section>

          <section
            aria-label="Saved addresses"
            className="rounded-2xl border border-[var(--border)] bg-white p-6 shadow-sm"
          >
            <h2 className="text-base font-semibold text-[var(--ink)]">Saved addresses</h2>
            <p className="mt-1 text-xs text-[var(--muted)]">
              Coordinates are used to estimate delivery ETA.
            </p>

            {addresses.length === 0 ? (
              <p className="mt-4 rounded-xl border border-dashed border-[var(--border)] p-4 text-center text-sm text-[var(--muted)]">
                No saved addresses yet.
              </p>
            ) : (
              <ul className="mt-4 divide-y divide-[var(--border)] rounded-xl border border-[var(--border)]">
                {addresses.map((addr) => (
                  <li key={addr.id} className="flex items-center justify-between gap-3 px-4 py-3">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="text-sm font-medium text-[var(--ink)]">{addr.city}</span>
                        {addr.is_default ? (
                          <span className="rounded-full bg-[var(--accent-soft)] px-2 py-0.5 text-xs font-semibold text-[var(--accent)]">
                            Default
                          </span>
                        ) : null}
                      </div>
                      <p className="mt-0.5 font-mono text-xs text-[var(--muted)]">
                        {addr.lat.toFixed(4)}, {addr.lng.toFixed(4)}
                      </p>
                    </div>
                    <button
                      type="button"
                      onClick={() => void handleDeleteAddress(addr.id)}
                      disabled={deletingId === addr.id}
                      className="shrink-0 rounded-lg border border-red-200 px-2.5 py-1 text-xs font-medium text-red-700 hover:bg-red-50 disabled:cursor-not-allowed disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-red-600"
                    >
                      {deletingId === addr.id ? "Deleting..." : "Delete"}
                    </button>
                  </li>
                ))}
              </ul>
            )}

            <form
              onSubmit={(e) => void handleAddAddress(e)}
              className="mt-5 space-y-3 border-t border-[var(--border)] pt-5"
              noValidate
            >
              <h3 className="text-sm font-semibold text-[var(--ink)]">Add address</h3>

              <div>
                <label
                  htmlFor="addr-city"
                  className="mb-1 block text-xs font-medium text-[var(--ink)]"
                >
                  City
                </label>
                <select
                  id="addr-city"
                  value={addrCity}
                  onChange={(e) => setAddrCity(e.target.value as CityName)}
                  className="w-full rounded-lg border border-[var(--border)] bg-white px-3 py-2 text-sm text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-soft)]"
                >
                  {CITIES.map((item) => (
                    <option key={item} value={item}>
                      {item}
                    </option>
                  ))}
                </select>
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label
                    htmlFor="addr-lat"
                    className="mb-1 block text-xs font-medium text-[var(--ink)]"
                  >
                    Latitude
                  </label>
                  <input
                    id="addr-lat"
                    type="number"
                    step="any"
                    value={addrLat}
                    onChange={(e) => setAddrLat(e.target.value)}
                    placeholder="12.9716"
                    className="w-full rounded-lg border border-[var(--border)] bg-white px-3 py-2 text-sm text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-soft)]"
                  />
                </div>
                <div>
                  <label
                    htmlFor="addr-lng"
                    className="mb-1 block text-xs font-medium text-[var(--ink)]"
                  >
                    Longitude
                  </label>
                  <input
                    id="addr-lng"
                    type="number"
                    step="any"
                    value={addrLng}
                    onChange={(e) => setAddrLng(e.target.value)}
                    placeholder="77.5946"
                    className="w-full rounded-lg border border-[var(--border)] bg-white px-3 py-2 text-sm text-[var(--ink)] focus:border-[var(--accent)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-soft)]"
                  />
                </div>
              </div>

              <label className="inline-flex cursor-pointer items-center gap-2 text-sm text-[var(--ink)]">
                <input
                  type="checkbox"
                  checked={addrDefault}
                  onChange={(e) => setAddrDefault(e.target.checked)}
                  className="accent-[var(--accent)]"
                />
                Set as default address
              </label>

              {addressError ? (
                <p role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800">
                  {addressError}
                </p>
              ) : null}

              <div>
                <button
                  type="submit"
                  disabled={addingAddress}
                  className="rounded-lg border border-[var(--accent)] bg-[var(--accent-soft)] px-4 py-2 text-sm font-semibold text-[var(--accent)] transition-colors hover:bg-[var(--accent)] hover:text-white disabled:cursor-not-allowed disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent)]"
                >
                  {addingAddress ? "Adding..." : "Add address"}
                </button>
              </div>
            </form>
          </section>
        </div>
      ) : null}
    </div>
  );
}

export default function ProfilePage() {
  return (
    <AppShell>
      <ProfileContent />
    </AppShell>
  );
}
