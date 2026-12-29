// Small progressive enhancements. Every page works without them, except the live similar-items hint and the mic.
"use strict";
(() => {
  // A message is shown once: not again when the page is refreshed.
  const settle = (url) => {
    ["msg", "err", "undo"].forEach((key) => url.searchParams.delete(key));
    history.replaceState(null, "", url.pathname + url.search + url.hash);
  };
  settle(new URL(location.href));

  // Filter toolbar: submit on change.
  document.querySelectorAll("form[data-autosubmit] select").forEach((el) => el.addEventListener("change", () => el.form.submit()));

  // Forms that need a yes first (delete, clear). Inline handlers are not allowed by the content security policy.
  document.querySelectorAll("form[data-confirm]").forEach((form) =>
    form.addEventListener("submit", (e) => { if (!confirm(form.dataset.confirm)) e.preventDefault(); }));

  // Forms that wait for Claude: say so, and do not send twice.
  document.querySelectorAll("form[data-busy]").forEach((form) => {
    form.addEventListener("submit", (e) => {
      if (form.classList.contains("busy")) { e.preventDefault(); return; }
      form.classList.add("busy");
      const note = document.createElement("span");
      note.className = "busy-note";
      note.textContent = form.dataset.busy;
      form.querySelector("button[type=submit]")?.after(note);
    });
    // Back on a page the browser kept as it was: the form can be used again.
    addEventListener("pageshow", (e) => { if (e.persisted) { form.classList.remove("busy"); form.querySelector(".busy-note")?.remove(); } });
  });

  // Say it or fill in the form (add item page).
  const tabs = document.querySelectorAll("a[data-tab]");
  tabs.forEach((t) => t.addEventListener("click", (e) => {
    e.preventDefault();
    tabs.forEach((x) => x.classList.toggle("active", x === t));
    document.querySelectorAll(".panel[data-panel]").forEach((p) => p.classList.toggle("active", p.dataset.panel === t.dataset.tab));
    try { history.replaceState(null, "", "?mode=" + t.dataset.tab); } catch (err) { /* not remembered */ }
  }));

  // Similar items you already watch, under the name field while typing.
  const nameInput = document.querySelector("[data-similar]");
  if (nameInput) {
    const brandInput = document.querySelector("[data-similar-brand]");
    const box = document.getElementById(nameInput.dataset.similar);
    let timer = null;
    const lookup = () => {
      const name = nameInput.value.trim();
      if (name.length < 3) { box.replaceChildren(); return; }
      const params = new URLSearchParams({ name, brand: brandInput ? brandInput.value.trim() : "", exclude: nameInput.dataset.exclude || "" });
      fetch("/api/items/similar?" + params).then((r) => r.json()).then((data) => {
        box.replaceChildren();
        if (!data.matches || !data.matches.length) return;
        const head = document.createElement("div");
        head.className = "help";
        head.textContent = data.matches[0].likely_duplicate ? "Looks like you already have this:" : "Similar items you already watch:";
        box.append(head);
        data.matches.forEach((m) => {
          const a = document.createElement("a");
          a.href = "/items/" + m.id;
          a.textContent = m.name + (m.category ? " · " + m.category : "");
          const s = document.createElement("span");
          s.textContent = Math.round(m.score * 100) + "% match";
          a.append(s);
          box.append(a);
        });
      }).catch(() => {});
    };
    const later = () => { clearTimeout(timer); timer = setTimeout(lookup, 300); };
    [nameInput, brandInput].filter(Boolean).forEach((el) => ["input", "change"].forEach((evt) => el.addEventListener(evt, later)));
    if (nameInput.value.trim().length >= 3) lookup();
  }

  // Photo preview.
  document.querySelectorAll("input[type=file][data-preview]").forEach((input) => input.addEventListener("change", () => {
    const img = document.getElementById(input.dataset.preview), file = input.files && input.files[0];
    if (!img || !file) return;
    img.src = URL.createObjectURL(file);
    img.style.display = "block";
  }));

  // Voice: speech becomes text in the browser (Web Speech API; needs HTTPS). Only the text is sent, after you
  // read it. Tap the mic to start, tap again to stop. Hidden where the browser has no speech recognition; the
  // keyboard's own dictation key works there.
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (SR) document.querySelectorAll("[data-voice]").forEach((button) => {
    const field = document.getElementById(button.dataset.voice);
    const status = button.closest(".talk")?.querySelector(".voice-status");
    const say = (text) => { if (status) status.textContent = text; };
    let rec = null;
    button.hidden = false;
    button.addEventListener("click", () => {
      if (rec) { rec.stop(); return; }
      const before = field.value.trim();
      rec = new SR();
      rec.lang = navigator.language || "en-GB";
      rec.interimResults = true;
      rec.continuous = true;
      rec.onresult = (e) => {
        const said = Array.from(e.results, (r) => r[0].transcript).join(" ").trim();
        field.value = (before && said ? before + " " : before) + said;
      };
      rec.onerror = (e) => say(e.error === "not-allowed" || e.error === "service-not-allowed"
        ? "The microphone is blocked here. Use the microphone key on your keyboard instead."
        : "Did not catch that. Tap the mic to try again.");
      rec.onend = () => {
        rec = null;
        button.classList.remove("listening");
        if (field.value.trim()) say("Stopped. Edit it if you like, then send.");
      };
      try { rec.start(); } catch (err) { rec = null; say("The microphone could not start. Try again."); return; }
      button.classList.add("listening");
      say("Listening. Tap the mic again to stop.");
    });
  });

  // Ask: an example fills the box.
  document.querySelectorAll("[data-example]").forEach((example) => example.addEventListener("click", () => {
    const box = document.getElementById("question");
    if (box) { box.value = example.textContent; box.focus(); }
  }));

  // A select with data-remember keeps its choice on this device (the model picker on Ask).
  document.querySelectorAll("select[data-remember]").forEach((select) => {
    const key = select.dataset.remember;
    try {
      const kept = localStorage.getItem(key);
      if (kept && [...select.options].some((o) => o.value === kept)) select.value = kept;
    } catch (err) { /* private mode: the default stays */ }
    select.addEventListener("change", () => { try { localStorage.setItem(key, select.value); } catch (err) { /* not kept */ } });
  });

  // The latest answer on Ask comes into view.
  document.getElementById("latest")?.scrollIntoView({ block: "nearest" });

  // ---------- motion: one spring per element, from where it is and how fast it moves, so it can always be caught ----------
  const calm = matchMedia("(prefers-reduced-motion: reduce)");
  const moving = new WeakMap();
  const at = (el) => moving.get(el) || moving.set(el, { x: 0, v: 0, raf: 0 }).get(el);
  function place(el, x, draw) { const m = at(el); cancelAnimationFrame(m.raf); m.x = x; m.v = 0; draw(x); }
  function spring(el, target, draw, { v, damping = 1, response = .35, done } = {}) {
    const m = at(el), k = (2 * Math.PI / response) ** 2, c = 4 * Math.PI * damping / response;
    cancelAnimationFrame(m.raf);
    if (v !== undefined) m.v = v;
    const end = () => { m.x = target; m.v = 0; draw(target); done?.(); };
    if (calm.matches) return end();
    let last = performance.now();
    const tick = (now) => {
      let dt = Math.min(.25, (now - last) / 1000); last = now;
      for (const step = dt / Math.ceil(dt / .004 || 1); dt > 1e-6; dt -= step) { m.v += (-k * (m.x - target) - c * m.v) * step; m.x += m.v * step; }
      if (Math.abs(m.x - target) < .4 && Math.abs(m.v) < 8) return end();
      draw(m.x); m.raf = requestAnimationFrame(tick);
    };
    m.raf = requestAnimationFrame(tick);
  }
  const project = (v) => v * .158;  // how far a flick carries on
  // Follow the finger along one axis once it clearly moves that way; `end` gets the position and speed on release.
  function drag(el, axis, { move, end, handle = el }) {
    let from = null, base = 0, trail = [], held = false;
    const pos = (e) => (axis === "x" ? e.clientX : e.clientY), other = (e) => (axis === "x" ? e.clientY : e.clientX);
    handle.addEventListener("pointerdown", (e) => { if (e.button) return; from = [pos(e), other(e)]; held = false; trail = [[pos(e), e.timeStamp]]; });
    handle.addEventListener("pointermove", (e) => {
      if (!from) return;
      const d = pos(e) - from[0], across = Math.abs(other(e) - from[1]);
      if (!held) {
        if (across > 10 && across > Math.abs(d)) { from = null; return; }
        if (Math.abs(d) < 10) return;
        held = true; handle.setPointerCapture(e.pointerId); cancelAnimationFrame(at(el).raf); base = at(el).x - d;
      }
      trail.push([pos(e), e.timeStamp]); if (trail.length > 6) trail.shift();
      move(base + d);
    });
    const up = () => {
      if (from && held) { const a = trail[0], b = trail[trail.length - 1]; end(at(el).x, b[1] > a[1] ? (b[0] - a[0]) / (b[1] - a[1]) * 1000 : 0); }
      from = null; setTimeout(() => { held = false; });
    };
    handle.addEventListener("pointerup", up); handle.addEventListener("pointercancel", up);
    handle.addEventListener("click", (e) => { if (held) { e.preventDefault(); e.stopPropagation(); } }, true);
  }

  // The More sheet can be pulled down to close it.
  const sheet = document.getElementById("more");
  if (sheet) {
    const draw = (y) => { sheet.style.transition = "none"; sheet.style.transform = `translateY(${y}px)`; };
    const release = () => { sheet.style.transition = sheet.style.transform = ""; at(sheet).x = 0; };
    drag(sheet, "y", { handle: sheet.querySelector(".grab"), move: (y) => place(sheet, y < 0 ? y * .25 : y, draw),
      end: (y, v) => { if (y + project(v) > sheet.offsetHeight * .4) { release(); sheet.hidePopover(); } else spring(sheet, 0, draw, { v, damping: .85, done: release }); } });
  }

  // ---------- Today: the tiles, and the card of the chosen one that you swipe away ----------
  const main = document.querySelector("main");
  const find = (q) => main.querySelector(q);
  const tiles = () => [...main.querySelectorAll(".tile")];
  const chosen = () => find(".tile[aria-current]");
  const cardOf = (tile) => document.getElementById("deal-" + tile.dataset.deal);
  let pulled = 0, tabAt = 0;  // how far the card is pulled, and where the background of its tile is
  let gone = null, wanted = null, busy = false, shown = -1e4;

  const drawTab = (x) => { tabAt = x; find(".tab").style.transform = `translateX(${x + pulled}px)`; };
  const seat = () => { if (find(".tab")) { place(find(".tab"), chosen().offsetLeft, drawTab); } };
  // The tile and its card move as one; the word for what happens shows underneath.
  function puller(tile) {
    const card = cardOf(tile), under = main.querySelectorAll(".under span");
    return (x) => {
      card.style.transform = x ? `translateX(${x}px)` : ""; tile.style.translate = x ? `${x}px` : ""; pulled = x; drawTab(tabAt);
      const seen = Math.min(1, Math.abs(x) / (main.clientWidth * .3));
      under.forEach((word, i) => { word.style.opacity = (i ? x < 0 : x > 0) ? seen : 0; });
    };
  }
  function reveal(behavior) {
    const s = find(".strip").getBoundingClientRect(), b = chosen().getBoundingClientRect(), room = 46;
    const by = b.left < s.left + room ? b.left - s.left - room : b.right > s.right - room ? b.right - s.right + room : 0;
    if (Math.abs(by) > 1) find(".strip").scrollBy({ left: by, behavior: calm.matches ? "instant" : behavior });
  }
  // Another deal: the background slides over to its tile and the card below changes.
  function choose(tile, still) {
    const was = chosen();
    if (tile === was) return;
    place(cardOf(was), 0, puller(was));
    was.removeAttribute("aria-current"); tile.setAttribute("aria-current", "true");
    cardOf(was).hidden = true; cardOf(tile).hidden = false;
    history.replaceState(null, "", tile.getAttribute("href"));
    if (still) return seat();
    spring(find(".tab"), tile.offsetLeft, drawTab, { response: .32 });
    if (!calm.matches) cardOf(tile).querySelector(".body").animate([{ opacity: .1 }, { opacity: 1 }], { duration: 200, easing: "ease-out" });
  }
  // The app decides what is on the page: a decision is sent as its form, and what comes back replaces the page.
  async function send(form) {
    const answer = await fetch(form.getAttribute("action"), { method: "POST", body: new URLSearchParams(new FormData(form)) });
    const page = new DOMParser().parseFromString(await answer.text(), "text/html");
    if (!answer.ok || !page.querySelector(".today .bar")) { location.assign(answer.ok ? answer.url : "/"); return new Promise(() => {}); }
    return () => { settle(new URL(answer.url)); show(page); };
  }
  function show(page) {
    const was = new Map(tiles().map((tile) => [tile.dataset.deal, tile.getBoundingClientRect().left])), along = find(".strip")?.scrollLeft || 0;
    main.replaceChildren(...page.querySelector("main").childNodes);
    shown = performance.now(); today();
    if (!find(".strip")) return;
    find(".strip").scrollLeft = along;
    const back = tiles().find((tile) => tile.dataset.deal === wanted) || tiles().find((tile) => gone?.undone && tile.dataset.deal === gone.deal);
    if (back) choose(back, true);
    wanted = null; reveal("instant"); chosen().focus({ preventScroll: true });
    if (calm.matches) return;
    if (gone?.undone) {  // back in from the side it left by
      const card = cardOf(chosen()), draw = puller(chosen());
      place(card, gone.side * main.clientWidth, draw); spring(card, 0, draw);
    } else [cardOf(chosen()), find(".tab")].forEach((el) => el.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 220, easing: "ease-out" }));
    tiles().forEach((tile) => {  // the others glide to their new place
      const from = was.get(tile.dataset.deal), by = from === undefined ? 0 : from - tile.getBoundingClientRect().left;
      if (by && !(gone?.undone && tile === chosen())) tile.animate([{ transform: `translateX(${by}px)` }, { transform: "none" }], { duration: 380, easing: "cubic-bezier(.32,.72,0,1)" });
    });
  }
  function failed() {
    main.querySelector(".toast")?.remove();
    const note = document.createElement("div"), text = document.createElement("span");
    note.className = "toast"; note.setAttribute("role", "alert"); text.textContent = "Not saved: no connection. Try again."; note.append(text); main.prepend(note);
  }
  // Left is Not now, right is Bought. The card slides away while the app stores it, and returns when it could not.
  async function leave(tile, side, v) {
    if (busy) return;
    busy = true;
    const card = cardOf(tile), draw = puller(tile);
    card.inert = true; gone = { deal: tile.dataset.deal, side };
    const away = new Promise((done) => spring(card, side * (main.clientWidth + 140), draw, { v, response: .3, done }));
    try { const [ready] = await Promise.all([send(card.querySelector(`form[data-side="${side < 0 ? "left" : "right"}"]`)), away]); ready(); }
    catch { await away; card.inert = false; spring(card, 0, draw, { v: 0 }); failed(); }
    busy = false;
  }
  // Scrolling with a finger or trackpad is the browser's own; a mouse can drag the tiles too.
  function browse(strip) {
    let from = null, base = 0, held = false, trail = [];
    strip.addEventListener("pointerdown", (e) => { if (e.pointerType !== "mouse" || e.button) return; from = e.clientX; base = strip.scrollLeft; held = false; trail = [[e.clientX, e.timeStamp]]; });
    strip.addEventListener("pointermove", (e) => {
      if (from === null) return;
      if (!held) { if (Math.abs(e.clientX - from) < 8) return; held = true; strip.classList.add("held"); strip.setPointerCapture(e.pointerId); }
      strip.scrollLeft = base - (e.clientX - from); trail.push([e.clientX, e.timeStamp]); if (trail.length > 6) trail.shift();
    });
    const up = () => {
      if (held) { const a = trail[0], b = trail[trail.length - 1]; strip.classList.remove("held"); strip.scrollBy({ left: b[1] > a[1] ? -(b[0] - a[0]) / (b[1] - a[1]) * 160 : 0, behavior: calm.matches ? "instant" : "smooth" }); }
      from = null; setTimeout(() => { held = false; });
    };
    strip.addEventListener("pointerup", up); strip.addEventListener("pointercancel", up);
    strip.addEventListener("click", (e) => { if (held) { e.preventDefault(); e.stopPropagation(); } }, true);
  }
  // Everything on Today that moves; again after each decision, on the new page.
  function today() {
    find("form[data-undo]")?.addEventListener("submit", async (e) => {
      if (!gone) return;  // decided on another page: an ordinary form
      e.preventDefault();
      if (busy) return;
      busy = true;
      try { const ready = await send(e.target); gone.undone = true; ready(); } catch { failed(); }
      gone = null; busy = false;
    });
    const strip = find(".strip");
    if (!strip) return;
    main.classList.add("moving"); pulled = 0; seat(); browse(strip);
    tiles().forEach((tile) => {
      const card = cardOf(tile), draw = puller(tile);
      tile.addEventListener("click", (e) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey) return;
        e.preventDefault();
        if (busy) { wanted = tile.dataset.deal; return; }
        choose(tile); reveal("smooth");
      });
      drag(card, "x", { move: (x) => place(card, x, draw), end: (x, v) => {
        const land = x + project(v);
        if (Math.abs(land) > main.clientWidth * .42 && land * x > 0) leave(tile, Math.sign(land), v);
        else spring(card, 0, draw, { v, damping: .85 });
      } });
      card.querySelectorAll("form[data-side]").forEach((form) => form.addEventListener("submit", (e) => {
        e.preventDefault();
        if (performance.now() - shown > 400) leave(tile, form.dataset.side === "left" ? -1 : 1);  // not a second tap meant for the last card
      }));
      card.querySelectorAll(".ladder input").forEach((shop) => shop.addEventListener("change", () => {
        const open = card.querySelector(".decide .main");
        open.href = shop.value; open.textContent = "Open " + shop.dataset.shop;
      }));
    });
  }
  if (document.body.classList.contains("today")) {
    today();
    new ResizeObserver(seat).observe(main);
    // Once on a device the card moves a little, to show that it can.
    let known = true;
    try { known = localStorage.getItem("dealwatch.nudged"); localStorage.setItem("dealwatch.nudged", "1"); } catch (err) { /* private mode: no nudge */ }
    if (!known && chosen() && !calm.matches) setTimeout(() => {
      const card = cardOf(chosen()), draw = puller(chosen());
      if (!busy && !at(card).x) spring(card, -64, draw, { response: .5, done: () => spring(card, 0, draw, { response: .45 }) });
    }, 900);
  }

  // Caches the icons only, so the app can be added to the Home Screen (needs HTTPS or localhost).
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
})();
