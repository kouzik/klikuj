(() => {
  "use strict";

  const store = {
    get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* private mode */ } },
  };

  // Toasts disappear even when animations are off
  setTimeout(() => document.querySelectorAll(".toast").forEach((t) => t.remove()), 4000);

  // ---------- forms ----------

  const enableButtons = () =>
    document.querySelectorAll("form.add-form button").forEach((b) => (b.disabled = false));

  // One handler in the capture phase: confirm first, then lock the buttons.
  document.addEventListener(
    "submit",
    (e) => {
      const form = e.target;
      const msg = (e.submitter && e.submitter.dataset.confirm) || form.dataset.confirm;
      if (msg && !confirm(msg)) {
        e.preventDefault();
        return;
      }
      if (form.classList.contains("add-form")) {
        // only after the form data is assembled (otherwise the pressed button's value would be lost)
        setTimeout(() => form.querySelectorAll("button").forEach((b) => (b.disabled = true)), 0);
        setTimeout(enableButtons, 8000); // fallback in case the submit fails
      }
    },
    true
  );

  // Back navigation (bfcache) - unlock the buttons
  window.addEventListener("pageshow", enableButtons);

  // Switching the entry day -> load the page for that day (for the entry labels)
  document.querySelectorAll('.add-form input[name="day"]').forEach((r, i) => {
    r.addEventListener("change", () => location.replace(i === 0 ? "/" : "/?day=" + r.value));
  });

  // Profile calendar: show the most recent weeks (on the right)
  document.querySelectorAll(".heat-grid").forEach((g) => (g.scrollLeft = g.scrollWidth));

  // ---------- live updates (polling /api/dnes) ----------

  const live = document.querySelector("[data-live]");
  if (live) {
    const mode = live.dataset.live;
    const pageDay = live.dataset.day;
    const pageGoal = Number(live.dataset.goal || 0);
    let last = null;
    let busy = false;

    const typing = () => {
      const a = document.activeElement;
      return !!a && a.tagName === "INPUT" && ["number", "text", "password"].includes(a.type) && a.value !== "";
    };
    const reload = () => { if (!typing()) location.reload(); };

    const apply = (data) => {
      if (data.day !== pageDay) return location.replace(mode === "overview" ? "/prehled" : "/");
      if (pageGoal && data.goal !== pageGoal) return reload();
      const key = JSON.stringify(data.members);
      if (mode === "overview") {
        if (last !== null && last !== key) reload();
        last = key;
        return;
      }
      const rows = document.querySelectorAll(".member[data-uid]");
      if (rows.length !== data.members.length) return reload();
      for (const m of data.members) {
        const li = document.querySelector('.member[data-uid="' + m.id + '"]');
        if (!li) return reload();
        if (Number(li.dataset.today) === m.today) continue;
        if (m.id === data.me) { reload(); continue; } // own state changed elsewhere
        li.dataset.today = m.today;
        li.querySelectorAll("[data-count]").forEach((el) => (el.textContent = m.today));
        li.querySelector("[data-bar]").style.width = m.pct + "%";
        li.classList.toggle("is-done", m.done);
        li.classList.remove("flash");
        void li.offsetWidth; // restart the animation
        li.classList.add("flash");
      }
      const dc = document.querySelector("[data-done-count]");
      if (dc) dc.textContent = data.done_count;
    };

    const poll = async () => {
      if (busy || document.hidden) return;
      busy = true;
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), 8000);
      try {
        const r = await fetch("/api/dnes", { cache: "no-store", credentials: "same-origin", signal: ctrl.signal });
        if (r.status === 401) return location.replace("/login");
        if (r.ok) apply(await r.json());
      } catch (e) {
        /* offline / timeout - try again next time */
      } finally {
        clearTimeout(timer);
        busy = false;
      }
    };

    setInterval(poll, 5000);
    document.addEventListener("visibilitychange", () => !document.hidden && poll());
    window.addEventListener("pageshow", (e) => e.persisted && poll());
    poll();
  }

  // ---------- PWA / push ----------

  const VAPID = document.body.dataset.vapid;
  const supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  const isIOS = /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const standalone = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch((err) => console.warn("SW registrace selhala", err));
  }

  function b64ToUint8(b64) {
    const pad = "=".repeat((4 - (b64.length % 4)) % 4);
    const raw = atob((b64 + pad).replace(/-/g, "+").replace(/_/g, "/"));
    return Uint8Array.from(raw, (c) => c.charCodeAt(0));
  }

  const sameKey = (sub) => {
    const k = sub.options && sub.options.applicationServerKey;
    if (!k) return true;
    const a = new Uint8Array(k), b = b64ToUint8(VAPID);
    return a.length === b.length && a.every((v, i) => v === b[i]);
  };

  async function currentSub() {
    if (!supported) return null;
    const reg = await navigator.serviceWorker.ready;
    const sub = await reg.pushManager.getSubscription();
    if (sub && !sameKey(sub)) { // server has a new key (e.g. restored from backup) -> drop the old subscription
      await sub.unsubscribe().catch(() => {});
      return null;
    }
    return sub;
  }

  async function post(url, body, timeoutMs = 15000) {
    const ctrl = new AbortController();
    const t = setTimeout(() => ctrl.abort(), timeoutMs);
    try {
      const r = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {}),
        credentials: "same-origin",
        signal: ctrl.signal,
      });
      if (!r.ok) throw new Error("HTTP " + r.status);
      return r.json();
    } finally {
      clearTimeout(t);
    }
  }

  async function subscribe() {
    const perm = await Notification.requestPermission();
    if (perm !== "granted") throw new Error("Notifikace nejsou povolené.");
    const reg = await navigator.serviceWorker.ready;
    let sub = await currentSub();
    if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToUint8(VAPID) });
    await post("/push/subscribe", sub.toJSON());
  }

  async function unsubscribe() {
    const sub = await currentSub();
    if (sub) {
      await post("/push/unsubscribe", { endpoint: sub.endpoint }).catch(() => {});
      await sub.unsubscribe();
    }
  }

  const czError = (err) => {
    const m = String((err && err.message) || err);
    if (/povolené/.test(m)) return m;
    if (/HTTP 400/.test(m)) return "Tenhle prohlížeč používá nepodporovanou push službu.";
    if (/HTTP 429/.test(m)) return "Chvilku počkej a zkus to znovu.";
    return "Nepodařilo se to. Zkus to prosím znovu, případně notifikace vypni a zapni.";
  };

  // Logout: first unsubscribe this device's notifications so they don't go to another account
  document.querySelectorAll("form[data-logout]").forEach((f) => {
    f.addEventListener("submit", (e) => {
      if (!supported) return;
      e.preventDefault();
      Promise.race([unsubscribe().catch(() => {}), new Promise((r) => setTimeout(r, 3000))]).then(() => f.submit());
    });
  });

  // Banner on the home page
  const banner = document.querySelector("[data-push-banner]");
  if (banner && store.get("klikuj-push-banner") !== "hidden") {
    banner.querySelector("[data-push-dismiss]").addEventListener("click", () => {
      banner.hidden = true;
      store.set("klikuj-push-banner", "hidden");
    });
    (async () => {
      if (!supported) {
        if (isIOS && !standalone) banner.hidden = false;
        return;
      }
      if (Notification.permission === "denied") return;
      const sub = await currentSub();
      if (!sub) banner.hidden = false;
      else post("/push/subscribe", sub.toJSON()).catch(() => {}); // refresh the binding to the account
    })();
  }

  // Settings page
  const card = document.getElementById("push-card");
  if (card) {
    const status = document.getElementById("push-status");
    const btnOn = document.getElementById("push-enable");
    const btnOff = document.getElementById("push-disable");
    const btnTest = document.getElementById("push-test");
    const iosHint = document.getElementById("ios-hint");

    const refresh = async () => {
      btnOn.hidden = btnOff.hidden = btnTest.hidden = true;
      if (!supported) {
        if (isIOS && !standalone) {
          iosHint.hidden = false;
          status.textContent = "Pro notifikace si nejdřív přidej Klikuj na plochu.";
        } else {
          status.textContent = "Tenhle prohlížeč notifikace nepodporuje.";
        }
        return;
      }
      if (Notification.permission === "denied") {
        status.textContent = "Notifikace jsou v prohlížeči zablokované. Povol je v nastavení webu nebo aplikace.";
        return;
      }
      const sub = await currentSub();
      if (sub) {
        status.textContent = "✓ Notifikace jsou na tomhle zařízení zapnuté.";
        btnOff.hidden = btnTest.hidden = false;
      } else {
        status.textContent = "Notifikace na tomhle zařízení nejsou zapnuté.";
        btnOn.hidden = false;
      }
    };

    const run = (btn, fn) => async () => {
      btn.disabled = true;
      try {
        await fn();
      } catch (err) {
        alert(czError(err));
      } finally {
        btn.disabled = false;
        refresh();
      }
    };

    btnOn.addEventListener("click", run(btnOn, subscribe));
    btnOff.addEventListener("click", run(btnOff, unsubscribe));
    btnTest.addEventListener(
      "click",
      run(btnTest, async () => {
        const r = await post("/push/test");
        if (!r.sent) throw new Error("not sent");
      })
    );
    refresh();
  }
})();
