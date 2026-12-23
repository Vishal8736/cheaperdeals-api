(() => {
  "use strict";
  const API = (window.SHOP_API || "/api").replace(/\/$/, "");
  const BIZ_RAW = window.SHOP_BIZ || "";   // a dedicated website shows one business (affiliate | pod | dropship) or one merged site (shop | content); empty = every business that is ON
  const BIZ = encodeURIComponent(BIZ_RAW);
  const Q = BIZ ? "?biz=" + BIZ : "";
  const $ = (s, r = document) => r.querySelector(s);
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  let cfg = { rates: { USD: { rate: "1", symbol: "$" } }, currency: "USD", ship_flat_usd: "0", free_over_usd: "0", countries: ["US"], methods: [{ id: "manual", label: "Pay later" }], open: true, name: "My Shop" };
  let cur = "USD";
  let products = [], cart = load(), cat = "All", query = "", sort = "", warmed = false;
  let wish = new Set(), recent = [], maxItems = 24, pmin = "", pmax = "", stockOnly = false;
  try { wish = new Set(JSON.parse(localStorage.getItem("wish") || "[]")); recent = JSON.parse(localStorage.getItem("recent") || "[]"); } catch {}
  const saveW = () => { try { localStorage.setItem("wish", JSON.stringify([...wish])); } catch {} };
  const AC = { name: "name", email: "email", phone: "tel", address1: "address-line1", address2: "address-line2", city: "address-level2", state: "address-level1", zip: "postal-code" };
  // v24.70: shop departments (a product type label -> department); anything unknown stays under its own label
  const DEPT = { "T-shirt": "Clothing", "Hoodie": "Clothing", "Cap": "Clothing", "Apron": "Clothing", "Mug": "Drinkware", "Water bottle": "Drinkware", "Coaster": "Drinkware", "Phone case": "Accessories", "Desk mat": "Accessories", "Mouse pad": "Accessories", "Notebook": "Accessories", "Tote bag": "Accessories", "Sticker": "Accessories", "Poster": "Wall art", "Canvas": "Wall art", "Framed poster": "Wall art", "Wallpaper": "Wall art", "Wall tapestry": "Wall art", "Wall clock": "Wall art", "Cushion": "Home", "Blanket": "Home", "Shower curtain": "Home", "Beach towel": "Home", "Jigsaw puzzle": "Home" };
  const dept = (p) => { const c = String(p.category || ""); const k = Object.keys(DEPT).find((x) => c.toLowerCase().startsWith(x.toLowerCase())); return k ? DEPT[k] : c; };

  // v24: Hindi/English toggle for the storefront's OWN text (nav, hero, cart, footer). Product titles/descriptions and blog posts
  // stay as your supplier/feed gives them (usually English) - translating those is not something a word list can do honestly.
  const I18N = {
    en: { search_ph: "Search products", help: "Help", track: "Track order", subtotal: "Subtotal", eyebrow: "Everyday deals, shipped to you",
      hero_h1: "Smart deals. Real savings.", hero_p: "Fair prices, tracked shipping and a secure checkout. Every order gets a tracking link you can check any time.",
      shop_now: "Shop now", secure_checkout: "Secure checkout", no_card: "No card data on our server", human_support: "Human support", all_products: "All products",
      empty_msg: "Nothing here yet. Check back soon.", deal_alerts: "Deal alerts", new_deals_h: "New deals in your inbox",
      new_deals_p: "Only new arrivals and real price drops. Unsubscribe by replying to any email.", your_email: "Your email", subscribe_btn: "Subscribe",
      help_report: "Help / report a problem", privacy: "Privacy", terms: "Terms", refunds: "Refunds", shipping_link: "Shipping",
      payment_note: "Payments are handled by our payment partner. We never see or store card details. Some products are partner links: we may earn a commission if you buy there, at no extra cost to you.",
      cart_title: "Your cart", shipping_label: "Shipping", checkout_btn: "Checkout", ebooks: "Ebooks" },
    hi: { search_ph: "Products search karo", help: "Help", track: "Order track karo", subtotal: "Subtotal", eyebrow: "Roz ke deals, ghar tak",
      hero_h1: "Smart deals. Asli bachat.", hero_p: "Sahi price, tracked shipping aur secure checkout. Har order ka tracking link milta hai.",
      shop_now: "Shop karo", secure_checkout: "Secure checkout", no_card: "Card data humare server par nahi", human_support: "Insaan se support", all_products: "Sab products",
      empty_msg: "Abhi kuch nahi hai. Thodi der mein dekho.", deal_alerts: "Deal alerts", new_deals_h: "Naye deals seedhe email mein",
      new_deals_p: "Sirf naye products aur asli price drop. Kisi bhi email ka reply karke unsubscribe karo.", your_email: "Aapka email", subscribe_btn: "Subscribe karo",
      help_report: "Help / problem batao", privacy: "Privacy", terms: "Terms", refunds: "Refund", shipping_link: "Shipping",
      payment_note: "Payment humara partner sambhalta hai; card details humare server par kabhi nahi aati. Kuch products partner link hain: wahan khareedne par humein commission mil sakta hai, aapko extra kuch nahi dena.",
      cart_title: "Aapka cart", shipping_label: "Shipping", checkout_btn: "Checkout karo", ebooks: "Ebooks" },
  };
  let lang = "en";
  function applyLang(l) {
    lang = I18N[l] ? l : "en";
    document.documentElement.lang = lang === "hi" ? "hi" : "en";
    for (const el of document.querySelectorAll("[data-i18n]")) { const k = el.getAttribute("data-i18n"); if (I18N[lang][k]) el.textContent = I18N[lang][k]; }
    for (const el of document.querySelectorAll("[data-i18n-ph]")) { const k = el.getAttribute("data-i18n-ph"); if (I18N[lang][k]) el.placeholder = I18N[lang][k]; }
    const b = $("#langb"); if (b) b.textContent = lang === "hi" ? "HI" : "EN";
  }

  function load() { try { const c = JSON.parse(localStorage.getItem("cart") || "[]"); return Array.isArray(c) ? c.filter((x) => x && x.id && x.qty > 0) : []; } catch { return []; } }
  function save() { try { localStorage.setItem("cart", JSON.stringify(cart)); } catch {} }
  const rate = () => Number((cfg.rates[cur] || { rate: 1 }).rate);
  const sym = (c = cur) => (cfg.rates[c] || { symbol: c + " " }).symbol;
  const r2 = (n) => Math.round((n + Number.EPSILON) * 100) / 100;
  const conv = (usd) => r2(Number(usd) * rate());            // same rule as the server: convert each unit, then multiply
  const money = (n, c = cur) => sym(c) + Number(n).toFixed(2);
  const minUsd = (p) => (p.variants && p.variants.length ? Math.min(...p.variants.map((v) => Number(v.price_usd))) : Number(p.price_usd));
  const price = (p) => conv(minUsd(p));
  const out = (p) => !p.affiliate && (p.variants && p.variants.length ? p.variants.every((v) => v.stock <= 0) : p.stock <= 0);
  // v24.61: a design with colours/sizes arrives as ONE product with `variants`; every variant keeps its own id/price/stock for the cart.
  const vmap = new Map();
  const vlabel = (v) => [v.a, v.b].filter(Boolean).join(" / ");
  function indexVariants() { vmap.clear(); for (const p of products) for (const v of p.variants || []) vmap.set(v.id, { ...p, variants: undefined, id: v.id, title: p.title + " (" + vlabel(v) + ")", price_usd: v.price_usd, stock: v.stock, image: v.img || p.image }); }
  const byId = (id) => vmap.get(id) || products.find((p) => p.id === id);
  // Partner products (affiliate): no cart, a link to the merchant through our tracked /shop/go address. The link is marked sponsored for search engines.
  const buy = (p, cls) => `<a href="${esc(API + p.go)}" target="_blank" rel="sponsored nofollow noopener" class="${cls}">Buy at ${esc(p.merchant)} <span class="material-symbols-outlined text-base align-middle">open_in_new</span></a>`;
  const addBtn = (p, aria) => (p.variants && p.variants.length > 1)
    ? `<button data-open="${p.id}" class="h-10 px-3 rounded-lg bg-surface-container-low hover:bg-secondary hover:text-white font-label-md text-label-md transition-colors" aria-label="Choose options for ${esc(p.title)}">Choose</button>`
    : p.affiliate
    ? buy(p, "h-10 px-3 rounded-lg bg-secondary text-white font-label-md text-label-md inline-flex items-center")
    : `<button data-add="${p.id}" class="w-10 h-10 rounded-lg bg-surface-container-low hover:bg-secondary hover:text-white flex items-center justify-center transition-colors" aria-label="${aria}"><span class="material-symbols-outlined text-lg">add_shopping_cart</span></button>`;
  const stars = (n) => "★★★★★☆☆☆☆☆".slice(5 - Math.round(n), 10 - Math.round(n));
  function toast(t, act) { const el = $("#toast"); el.innerHTML = esc(t) + (act ? ` <button data-cartopen class="underline ml-2 font-semibold">${esc(act)}</button>` : ""); el.hidden = false; clearTimeout(toast.t); toast.t = setTimeout(() => (el.hidden = true), 2600); }

  // The first call after the server slept can take ~40 s on a free plan: wait for it instead of failing.
  async function api(path, opts = {}, ms = 70000) {
    const ctl = new AbortController(); const t = setTimeout(() => ctl.abort(), ms);
    try {
      const r = await fetch(API + path, { ...opts, signal: ctl.signal, headers: { "Content-Type": "application/json", ...(opts.headers || {}) } });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(j.error || j.detail || "Something went wrong. Please try again.");
      return j;
    } catch (e) { throw new Error(e.name === "AbortError" ? "The server is taking too long. Please try again in a minute." : e.message); }
    finally { clearTimeout(t); }
  }
  function warm() { if (!warmed) { warmed = true; fetch(API + "/ping", { cache: "no-store" }).catch(() => {}); } }

  function totals() {
    let usd = 0, sub = 0;
    for (const l of cart) { const p = byId(l.id); if (p) { usd += Number(p.price_usd) * l.qty; sub += price(p) * l.qty; } }
    const free = Number(cfg.free_over_usd);
    const ship = !cart.length ? 0 : (free > 0 && usd >= free ? 0 : conv(cfg.ship_flat_usd));
    return { sub: r2(sub), ship, total: r2(sub + ship) };
  }
  function img(p, cls) {
    return p.image ? `<img src="${esc(p.image)}" alt="${esc(p.title)}" loading="lazy" class="${cls}" onerror="this.replaceWith(Object.assign(document.createElement('div'),{className:'${cls} flex items-center justify-center bg-surface-container-low text-outline',innerHTML:'<span class=\\'material-symbols-outlined text-4xl\\'>image</span>'}))">`
      : `<div class="${cls} flex items-center justify-center bg-surface-container-low text-outline"><span class="material-symbols-outlined text-4xl">image</span></div>`;
  }

  function renderHead() {
    document.title = cfg.name + (cfg.tagline ? " - " + cfg.tagline : "");
    const n = cfg.name || "My Shop", cut = n.length > 5 ? Math.ceil(n.length / 2) : n.length;
    $("#n1").textContent = n.slice(0, cut); $("#n2").textContent = n.slice(cut);
    $("#tag").textContent = cfg.tagline || ""; if (cfg.tagline) $("#h1").textContent = cfg.tagline;
    const a = $("#announce"); a.textContent = cfg.announce || ""; a.hidden = !cfg.announce;
    const free = Number(cfg.free_over_usd);
    $("#shipinfo").textContent = free > 0 ? `Free shipping over ${money(conv(free))}` : "Fair shipping";
    $("#delivery").textContent = cfg.delivery_days ? `Delivery about ${cfg.delivery_days} days` : "";
    $("#supinfo").textContent = cfg.support_email || "Email us any time";
    $("#cur").innerHTML = Object.keys(cfg.rates).map((c) => `<option ${c === cur ? "selected" : ""}>${esc(c)}</option>`).join("");
    $("#cur").hidden = Object.keys(cfg.rates).length < 2;
    $("#copy").textContent = `© ${new Date().getFullYear()} ${n}`;
    const aff = cfg.mode === "affiliate";   // affiliate business: no cart, no checkout, no order tracking - only "Buy at <merchant>" links
    $("#cartb").style.display = aff ? "none" : ""; $("#trackb").style.display = aff ? "none" : "";
    // Ebooks have their own catalog (ebooks.html) with no cart; link to it from here whenever this site can reach it: the "content"
    // merged site (affiliate + ebook) and the undifferentiated "everything" bundle (empty SHOP_BIZ).
    $("#ebooksb").style.display = (BIZ_RAW === "content" || BIZ_RAW === "") ? "" : "none";
    if (aff) { $("#shipinfo").textContent = "Best deals from trusted stores"; $("#delivery").textContent = "You buy on the merchant's own site"; }
    else if (!cfg.open) { const a2 = $("#announce"); a2.hidden = false; a2.textContent = "The store is closed for now. You can browse, but ordering is paused."; }
  }
  function card(p) {
    return `<article class="bg-white rounded-xl shadow-sm hover:shadow-md transition-shadow overflow-hidden flex flex-col">
      <div style="position:relative"><button data-open="${p.id}" class="block text-left w-full">${img(p, "w-full aspect-square object-cover")}</button>
        <button data-wish="${p.id}" aria-label="Save for later" aria-pressed="${wish.has(p.id)}" style="position:absolute;top:8px;right:8px;width:34px;height:34px;border-radius:9999px;background:rgba(255,255,255,.92);font-size:18px;line-height:1;color:${wish.has(p.id) ? "#dc2626" : "#555"}">${wish.has(p.id) ? "♥" : "♡"}</button>
        ${out(p) ? '<span style="position:absolute;left:8px;top:8px;background:#111;color:#fff;font-size:11px;padding:2px 8px;border-radius:9999px">Sold out</span>' : ""}</div>
      <div class="p-space-md flex flex-col gap-1 flex-1"><span class="font-badge-micro text-badge-micro text-secondary uppercase tracking-wider truncate">${esc(p.category || "Deal")}</span>
        <h3 class="font-label-md text-label-md font-semibold line-clamp-2 min-h-[36px]">${esc(p.title)}</h3>${p.reviews ? `<div class="font-body-sm text-body-sm text-on-surface-variant"><span class="text-amber-500">${stars(p.rating)}</span> ${p.rating} (${p.reviews})</div>` : ""}
        <div class="mt-auto flex items-center justify-between pt-1"><span class="font-price-md text-price-md">${p.variants && p.variants.length > 1 && new Set(p.variants.map((v) => v.price_usd)).size > 1 ? "From " : ""}${money(price(p))}</span>
        ${out(p) ? '<span class="font-label-md text-label-md text-on-surface-variant">Sold out</span>' : addBtn(p, "Add " + esc(p.title) + " to cart")}</div></div></article>`;
  }
  const filtersOn = () => cat !== "All" || query.trim() || pmin !== "" || pmax !== "" || stockOnly || sort;
  function renderShop() {
    const cats = ["All", ...new Set(products.map(dept).filter(Boolean))];
    const chip = (c, label, on) => `<button data-cat="${esc(c)}" class="px-space-md py-1 rounded-full font-label-md text-label-md ${on ? "bg-primary-container text-white" : "bg-surface-container-low hover:bg-surface-container"}">${esc(label)}</button>`;
    const inp = "h-8 px-2 rounded-full bg-surface-container-low font-label-md text-label-md";
    const sel = (v, l) => `<option value="${v}" ${sort === v ? "selected" : ""}>${l}</option>`;
    const ctrlSig = [cats.join(","), cat, wish.size, sym()].join("|");
    if (ctrlSig !== renderShop.ctrl) { renderShop.ctrl = ctrlSig; $("#cats").innerHTML = products.length ? (cats.length > 1 ? cats.map((c) => chip(c, c, c === cat)).join("") : "") + (wish.size ? chip("__saved", `♥ Saved (${wish.size})`, cat === "__saved") : "")
      + `<select data-sortsel aria-label="Sort" class="${inp}">${sel("", "Featured")}${sel("lo", "Price: low to high")}${sel("hi", "Price: high to low")}${sel("az", "Name: A to Z")}</select>`
      + `<input data-pmin type="number" min="0" inputmode="decimal" placeholder="Min ${esc(sym())}" value="${esc(pmin)}" aria-label="Minimum price" class="${inp}" style="width:84px"><input data-pmax type="number" min="0" inputmode="decimal" placeholder="Max ${esc(sym())}" value="${esc(pmax)}" aria-label="Maximum price" class="${inp}" style="width:84px">`
      + `<label class="inline-flex items-center gap-1 font-label-md text-label-md"><input data-stock type="checkbox" ${stockOnly ? "checked" : ""}> In stock</label>` : "";}   // the controls are rebuilt only when their structure changes, so a price box never loses focus while you type or tab
    const sync = (sel, v) => { const el = $("#cats").querySelector(sel); if (el && document.activeElement !== el && el.value !== v) el.value = v; };
    sync("[data-pmin]", pmin); sync("[data-pmax]", pmax); sync("[data-sortsel]", sort); const sk = $("#cats").querySelector("[data-stock]"); if (sk) sk.checked = stockOnly;
    const q = query.trim().toLowerCase(), lo = pmin === "" ? null : Number(pmin), hi = pmax === "" ? null : Number(pmax);
    const list = products.filter((p) => (cat === "All" || (cat === "__saved" ? wish.has(p.id) : dept(p) === cat)) && (!q || (p.title + " " + p.category + " " + (p.description || "")).toLowerCase().includes(q))
      && (lo === null || price(p) >= lo) && (hi === null || price(p) <= hi) && (!stockOnly || !out(p)));
    if (sort === "az") list.sort((a, b) => a.title.localeCompare(b.title));
    else if (sort) list.sort((a, b) => (sort === "lo" ? 1 : -1) * (Number(price(a)) - Number(price(b))));
    const sig = [cat, sort, query, pmin, pmax, stockOnly].join("|"); if (sig !== renderShop.sig) { maxItems = 24; renderShop.sig = sig; }
    $("#rescount").innerHTML = products.length ? `${list.length} product${list.length === 1 ? "" : "s"}${filtersOn() ? ` · <button data-clear class="underline text-secondary">Clear filters</button>` : ""}` : "";
    $("#more").innerHTML = list.length > maxItems ? `<button data-more class="h-11 px-6 rounded-lg bg-surface-container-low hover:bg-surface-container font-label-md text-label-md">Show more (${list.length - maxItems} left)</button>` : "";
    $("#grid").innerHTML = list.slice(0, maxItems).map(card).join(""); $("#empty").hidden = list.length > 0;
    renderRecent(cat === "All" && !q);
    $("#spot").innerHTML = products.slice(0, 3).map((p) => `<div class="bg-white rounded-xl p-space-md shadow-sm hover:shadow-md flex items-center gap-space-md">
      <button data-open="${p.id}" class="shrink-0">${img(p, "w-24 h-24 rounded-lg object-cover")}</button>
      <div class="flex-1 min-w-0"><span class="font-badge-micro text-badge-micro text-secondary uppercase">${esc(p.category || "New")}</span><h3 class="font-headline-sm text-headline-sm truncate">${esc(p.title)}</h3><span class="font-price-lg text-price-lg">${money(price(p))}</span></div>
      ${addBtn(p, "Add to cart")}</div>`).join("");
  }
  const mini = (p) => `<button data-open="${p.id}" class="text-left" style="width:140px;flex:none">${img(p, "w-full aspect-square object-cover rounded-lg")}<div class="font-body-sm text-body-sm line-clamp-2 mt-1">${esc(p.title)}</div><div class="font-label-md text-label-md font-semibold">${money(price(p))}</div></button>`;
  function renderRecent(show) {
    const items = recent.map((id) => products.find((p) => p.id === id)).filter(Boolean);
    $("#recent").innerHTML = show && items.length ? `<h3 class="font-headline-sm text-headline-sm mb-space-sm">Recently viewed</h3><div class="flex gap-space-md pb-2" style="overflow-x:auto;max-width:100%">${items.map(mini).join("")}</div>` : "";
  }
  function renderCart() {
    cart = cart.filter((l) => byId(l.id)); save();
    const t = totals(), n = cart.reduce((s, l) => s + l.qty, 0);
    $("#cnt").textContent = n; $("#sub").textContent = money(t.sub); $("#csub").textContent = money(t.sub);
    $("#cship").textContent = t.ship ? money(t.ship) : cart.length ? "Free" : "-";
    $("#gocheck").disabled = !cart.length; $("#gocheck").classList.toggle("opacity-50", !cart.length);
    const usd0 = cart.reduce((a, l) => { const p = byId(l.id); return a + (p ? Number(p.price_usd) * l.qty : 0); }, 0), free0 = Number(cfg.free_over_usd);
    const bar = cart.length && free0 > 0 ? `<div class="font-body-sm text-body-sm">${usd0 >= free0 ? "You get free shipping 🎉" : `Add ${money(conv(free0 - usd0))} more for free shipping`}</div><div style="height:6px;background:#e5e7eb;border-radius:9999px;margin-bottom:8px"><div style="height:6px;width:${Math.min(100, Math.round((usd0 / free0) * 100))}%;background:#16a34a;border-radius:9999px"></div></div>` : "";
    $("#lines").innerHTML = cart.length ? bar + cart.map((l) => { const p = byId(l.id); return `<div class="flex gap-space-md">${img(p, "w-16 h-16 rounded-lg object-cover shrink-0")}
      <div class="flex-1 min-w-0"><div class="font-label-md text-label-md font-semibold truncate">${esc(p.title)}</div><div class="font-body-sm text-body-sm text-on-surface-variant">${money(price(p))}</div>
      <div class="flex items-center gap-2 mt-1"><button data-dec="${p.id}" class="w-7 h-7 rounded bg-surface-container-low" aria-label="Less">-</button><span>${l.qty}</span><button data-inc="${p.id}" class="w-7 h-7 rounded bg-surface-container-low" aria-label="More">+</button><button data-rm="${p.id}" class="ml-auto text-error font-body-sm text-body-sm">Remove</button></div></div></div>`; }).join("")
      : `<p class="text-on-surface-variant text-center py-10">Your cart is empty.</p>`;
  }
  function add(id, d = 1) {
    const p = byId(id); if (!p || p.affiliate) return; warm();
    const l = cart.find((x) => x.id === id); const q = (l ? l.qty : 0) + d;
    if (q > p.stock) return toast(`Only ${p.stock} in stock`);
    if (q <= 0) cart = cart.filter((x) => x.id !== id); else if (l) l.qty = q; else cart.push({ id, qty: q });
    renderCart(); if (d > 0) { toast("Added to cart", "View cart"); try { $("#cartb").animate([{ transform: "scale(1.2)" }, { transform: "scale(1)" }], { duration: 250 }); } catch {} }
  }

  const ov = $("#ov"), cartEl = $("#cart"), modal = $("#modal");
  function closeAll() { ov.hidden = cartEl.hidden = modal.hidden = true; document.body.style.overflow = ""; if (location.hash.startsWith("#p=")) try { history.replaceState(null, "", location.pathname + location.search); } catch {} }
  function openCart() { if (cfg.mode === "affiliate") return; warm(); renderCart(); ov.hidden = cartEl.hidden = false; document.body.style.overflow = "hidden"; }
  function openModal(html) { cartEl.hidden = true; $("#mbody").innerHTML = html; ov.hidden = modal.hidden = false; document.body.style.overflow = "hidden"; modal.scrollTop = 0; }
  const closeBtn = '<button data-close class="material-symbols-outlined float-right" aria-label="Close">close</button>';
  const field = (n, l, extra = "") => `<label class="block"><span class="font-label-md text-label-md">${l}</span><input name="${n}" autocomplete="${AC[n] || "off"}" required ${extra} class="mt-1 w-full h-10 px-3 rounded-lg bg-surface-container-low focus:outline-none focus:ring-2 focus:ring-secondary"></label>`;

  function chooser(g, a, b) {
    const vs = g.variants, colours = [...new Set(vs.map((v) => v.a))];
    a = colours.includes(a) ? a : colours[0];
    const sizes = vs.filter((v) => v.a === a); const cur2 = sizes.find((v) => v.b === b) || sizes.find((v) => v.stock > 0) || sizes[0];
    const chip = (on, attrs, txt, dis) => `<button ${attrs} class="px-3 h-9 rounded-full border ${on ? "bg-primary-container text-white border-transparent" : "border-outline-variant bg-white"} ${dis ? "opacity-40" : ""} font-label-md text-label-md">${esc(txt)}</button>`;
    const html = `<div class="grid gap-2"><div><span class="font-label-md text-label-md">${esc(g.opt_names[0])}: <b>${esc(a)}</b></span><div class="flex flex-wrap gap-2 mt-1">${colours.map((c) => chip(c === a, `data-pid="${g.id}" data-va="${esc(c)}"`, c)).join("")}</div></div>
      ${g.opt_names[1] ? `<div><span class="font-label-md text-label-md">${esc(g.opt_names[1])}: <b>${esc(cur2.b)}</b></span><div class="flex flex-wrap gap-2 mt-1">${sizes.map((v) => chip(v.id === cur2.id, `data-pid="${g.id}" data-va="${esc(a)}" data-vb="${esc(v.b)}"`, v.b, v.stock <= 0)).join("")}</div></div>` : ""}</div>`;
    return { html, v: cur2 };
  }
  function product(id, a, b) {
    const g = products.find((x) => x.id === id);
    const ch = g && g.variants ? chooser(g, a, b) : null;
    const p = ch ? { ...g, ...vmap.get(ch.v.id), title: g.title } : byId(id); if (!p) return;
    const gid = g ? g.id : p.id;
    recent = [gid, ...recent.filter((x) => x !== gid)].slice(0, 8); try { localStorage.setItem("recent", JSON.stringify(recent)); history.replaceState(null, "", "#p=" + gid); } catch {}
    const rel = products.filter((x) => x.id !== gid && dept(x) === dept(g || p)).slice(0, 4);
    openModal(`${closeBtn}<div class="grid gap-space-md" style="grid-template-columns:minmax(0,1fr)">${p.image ? `<button data-zoom="${esc(p.image)}" class="block" aria-label="Zoom picture" style="cursor:zoom-in">${img(p, "w-full max-h-80 object-contain rounded-lg")}</button>` : img(p, "w-full max-h-80 object-contain rounded-lg")}<span class="font-badge-micro text-badge-micro text-secondary uppercase">${esc(p.category)}</span>
      <h3 class="font-headline-md text-headline-md">${esc(p.title)}</h3>${p.bullets && p.bullets.length > 1 ? `<ul class="list-disc pl-5 text-on-surface-variant">${p.bullets.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : `<p class="text-on-surface-variant whitespace-pre-line">${esc(p.description)}</p>`}
      ${p.delivery ? `<div class="grid gap-1 font-body-sm text-body-sm text-on-surface-variant border border-outline-variant rounded-lg p-space-sm"><span>🚚 ${esc(p.delivery)}</span><span>🔒 Secure checkout · ↩ See our Returns page · 🖨 Printed just for you</span></div>` : ""}
      ${p.affiliate ? `<div class="flex items-center justify-between"><span class="font-price-xl text-price-xl">${money(price(p))}</span><span class="font-body-sm text-body-sm text-on-surface-variant">sold by ${esc(p.merchant)}</span></div>
      ${buy(p, "h-12 bg-secondary hover:bg-on-secondary-container text-white rounded-lg font-label-md text-label-md inline-flex items-center justify-center")}
      <p class="font-body-sm text-body-sm text-on-surface-variant">Partner link: we may earn a commission if you buy, at no extra cost to you. Price and availability are set by ${esc(p.merchant)} and can change.</p>`
      : `<div class="flex items-center justify-between"><span class="font-price-xl text-price-xl">${money(price(p))}</span><span class="font-body-sm text-body-sm text-on-surface-variant">${p.stock} in stock</span></div>
      ${ch ? ch.html : ""}
      <div class="flex gap-2"><input id="mq" type="number" min="1" max="${Math.max(1, p.stock)}" value="1" aria-label="Quantity" class="w-20 h-12 px-2 rounded-lg bg-surface-container-low text-center">
        <button data-add="${p.id}" data-qtyel="#mq" data-then="cart" ${p.stock <= 0 ? "disabled" : ""} class="flex-1 h-12 bg-secondary hover:bg-on-secondary-container text-white rounded-lg font-label-md text-label-md ${p.stock <= 0 ? "opacity-50" : ""}">${p.stock <= 0 ? "Sold out" : "Add to cart"}</button></div>`}
      <div class="flex gap-2"><button data-wish="${gid}" class="h-10 px-4 rounded-lg bg-surface-container-low font-label-md text-label-md">${wish.has(gid) ? "♥ Saved" : "♡ Save"}</button><button data-share="${gid}" class="h-10 px-4 rounded-lg bg-surface-container-low font-label-md text-label-md">Share</button></div>
      <div id="revs" class="border-t border-outline-variant pt-space-md"><div class="skeleton h-10 rounded-lg"></div></div>
      ${rel.length ? `<div class="border-t border-outline-variant pt-space-md"><h4 class="font-headline-sm text-headline-sm mb-2">You may also like</h4><div class="flex gap-space-md pb-2" style="overflow-x:auto;max-width:100%">${rel.map(mini).join("")}</div></div>` : ""}</div>`);
    api(`/shop/reviews/${p.id}`, {}, 20000).then((r) => {
      const el = $("#revs"); if (!el) return;
      el.innerHTML = `<h4 class="font-headline-sm text-headline-sm mb-1">Customer reviews</h4>${r.reviews.length ? r.reviews.map((v) => `<div class="mb-2"><span class="text-amber-500">${stars(v.rating)}</span> <b>${esc(v.title)}</b><div class="font-body-sm text-body-sm text-on-surface-variant">${esc(v.name)} · ${esc(v.when)}</div><p class="whitespace-pre-line">${esc(v.body)}</p></div>`).join("") : '<p class="text-on-surface-variant">No reviews yet.</p>'}<button data-review="${p.id}" class="underline text-secondary">Bought this? Write a review</button>`;
    }).catch(() => { const el = $("#revs"); if (el) el.remove(); });
  }
  function reviewForm(id) {
    const p = byId(id); let last = {}; try { last = JSON.parse(localStorage.getItem("last") || "{}"); } catch {}
    openModal(`${closeBtn}<h3 class="font-headline-md text-headline-md mb-1">Review: ${esc(p ? p.title : "")}</h3><p class="font-body-sm text-body-sm text-on-surface-variant mb-space-md">Only customers with a paid order can review. We check your order number and email.</p>
      <form id="rvf" class="grid gap-space-sm">${field("order", "Order number", `value="${esc(last.n || "")}" placeholder="W1001"`)}${field("email", "Email on the order", 'type="email"')}
      <label class="block"><span class="font-label-md text-label-md">Rating</span><select name="rating" class="mt-1 w-full h-10 px-3 rounded-lg bg-surface-container-low"><option value="5">5 - Excellent</option><option value="4">4 - Good</option><option value="3">3 - OK</option><option value="2">2 - Poor</option><option value="1">1 - Bad</option></select></label>
      <label class="block"><span class="font-label-md text-label-md">Title</span><input name="title" maxlength="120" class="mt-1 w-full h-10 px-3 rounded-lg bg-surface-container-low"></label>
      <label class="block"><span class="font-label-md text-label-md">Your review</span><textarea name="body" required rows="4" maxlength="1500" class="mt-1 w-full px-3 py-2 rounded-lg bg-surface-container-low"></textarea></label>
      <p id="err" class="text-error font-body-sm text-body-sm" role="alert"></p><button class="h-11 bg-secondary text-white rounded-lg font-label-md text-label-md">Send review</button></form>`);
    $("#rvf").addEventListener("submit", async (e) => { e.preventDefault(); const f = Object.fromEntries(new FormData(e.target)); try { const r = await api("/shop/reviews", { method: "POST", body: JSON.stringify({ ...f, product_id: id }) }); $("#mbody").innerHTML = `${closeBtn}<p class="py-6 text-center">${esc(r.note)}</p>`; } catch (x) { $("#err").textContent = x.message; } });
  }
  function help(pre = {}) {
    let last = {}; try { last = JSON.parse(localStorage.getItem("last") || "{}"); } catch {}
    const opt = (v, l) => `<option value="${v}" ${pre.kind === v ? "selected" : ""}>${l}</option>`;
    openModal(`${closeBtn}<h3 class="font-headline-md text-headline-md mb-1">Help and feedback</h3><p class="font-body-sm text-body-sm text-on-surface-variant mb-space-md">Tell us what happened. We reply by email${cfg.support_email ? " (or write to " + esc(cfg.support_email) + ")" : ""}.</p>
      <form id="hf" class="grid gap-space-sm"><input name="website" tabindex="-1" autocomplete="off" class="hidden" aria-hidden="true">
      <label class="block"><span class="font-label-md text-label-md">What is this about?</span><select name="kind" class="mt-1 w-full h-10 px-3 rounded-lg bg-surface-container-low">${opt("issue", "Problem with my order")}${opt("return", "Return or refund")}${opt("question", "A question")}${opt("feedback", "Feedback")}</select></label>
      ${field("name", "Your name", 'autocomplete="name"')}${field("email", "Email", 'type="email" autocomplete="email"')}
      <label class="block"><span class="font-label-md text-label-md">Order number (if it is about an order)</span><input name="order" value="${esc(pre.order || last.n || "")}" placeholder="W1001" class="mt-1 w-full h-10 px-3 rounded-lg bg-surface-container-low"></label>
      <label class="block"><span class="font-label-md text-label-md">Rating of your experience (optional)</span><select name="rating" class="mt-1 w-full h-10 px-3 rounded-lg bg-surface-container-low"><option value="0">-</option><option value="5">5 - Excellent</option><option value="4">4</option><option value="3">3</option><option value="2">2</option><option value="1">1 - Bad</option></select></label>
      <label class="block"><span class="font-label-md text-label-md">Message</span><textarea name="message" required rows="4" maxlength="3000" class="mt-1 w-full px-3 py-2 rounded-lg bg-surface-container-low"></textarea></label>
      <p id="err" class="text-error font-body-sm text-body-sm" role="alert"></p><button id="hs" class="h-11 bg-secondary text-white rounded-lg font-label-md text-label-md">Send</button></form>`);
    $("#hf").addEventListener("submit", async (e) => { e.preventDefault(); const b = $("#hs"); b.disabled = true; try { const r = await api("/shop/tickets", { method: "POST", body: JSON.stringify(Object.fromEntries(new FormData(e.target))) });
      try { localStorage.setItem("ticket", r.token); } catch {} ticket(r.token, true); } catch (x) { $("#err").textContent = x.message; b.disabled = false; } });
  }
  async function ticket(token, fresh = false) {
    openModal(`${closeBtn}<div class="skeleton h-24 rounded-lg"></div>`);
    try {
      const t = await api(`/shop/tickets/${encodeURIComponent(token)}`, {}, 20000);
      $("#mbody").innerHTML = `${closeBtn}<h3 class="font-headline-md text-headline-md">${fresh ? "We got your message" : "Your message"} (#${t.id})</h3><p class="font-body-sm text-body-sm text-on-surface-variant mb-space-sm">Status: <b>${esc(t.status)}</b>${t.order ? " · order " + esc(t.order) : ""}. Save this link to read our reply: ${link2(t.token)}</p>
        <div class="grid gap-2 mb-space-md">${t.messages.map((m) => `<div class="rounded-lg p-space-sm ${m.who === "admin" ? "bg-secondary-fixed/30" : "bg-surface-container-low"}"><div class="font-badge-micro text-badge-micro uppercase text-on-surface-variant">${m.who === "admin" ? esc(cfg.name) : "You"}</div><div class="whitespace-pre-line">${esc(m.body)}</div></div>`).join("")}</div>
        <form id="trp" class="grid gap-2"><textarea name="message" required rows="3" placeholder="Add a reply" class="px-3 py-2 rounded-lg bg-surface-container-low"></textarea><p id="err" class="text-error font-body-sm text-body-sm"></p><button class="h-10 bg-primary-container text-white rounded-lg">Send reply</button></form>`;
      $("#trp").addEventListener("submit", async (e) => { e.preventDefault(); try { await api(`/shop/tickets/${encodeURIComponent(token)}/reply`, { method: "POST", body: JSON.stringify({ message: new FormData(e.target).get("message") }) }); ticket(token); } catch (x) { $("#err").textContent = x.message; } });
    } catch (x) { $("#mbody").innerHTML = `${closeBtn}<p class="text-error">${esc(x.message)}</p>`; }
  }
  const link2 = (t) => `<a class="text-secondary underline break-all" href="/#ticket=${esc(t)}">${esc(location.origin)}/#ticket=${esc(t)}</a>`;
  function checkout() {
    if (!cfg.open) return toast("The store is closed for now");
    const t = totals(); const co = cfg.countries.map((c) => `<option>${esc(c)}</option>`).join("");
    openModal(`${closeBtn}<h3 class="font-headline-md text-headline-md mb-space-md">Checkout</h3>
      <form id="cof" class="grid gap-space-sm">${field("name", "Full name", 'autocomplete="name"')}${field("email", "Email", 'type="email" autocomplete="email"')}${field("phone", "Phone (for the courier)", 'type="tel" autocomplete="tel"')}
        ${field("address1", "Address", 'autocomplete="address-line1"')}<div class="grid grid-cols-2 gap-space-sm">${field("city", "City")}${field("state", "State")}</div>
        <div class="grid grid-cols-2 gap-space-sm">${field("zip", "PIN / ZIP", 'autocomplete="postal-code"')}<label class="block"><span class="font-label-md text-label-md">Country</span><select name="country" class="mt-1 w-full h-10 px-3 rounded-lg bg-surface-container-low">${co}</select></label></div>
        <div class="bg-surface-container-low rounded-lg p-space-md font-body-sm text-body-sm"><div class="flex justify-between"><span>Subtotal</span><span id="qs">${money(t.sub)}</span></div><div class="flex justify-between"><span>Shipping</span><span id="qh">${t.ship ? money(t.ship) : "Free"}</span></div><div class="flex justify-between font-label-md text-label-md font-bold mt-1"><span>Total (${esc(cur)})</span><span id="qt">${money(t.total)}</span></div></div>
        <fieldset class="grid gap-1"><legend class="font-label-md text-label-md mb-1">How do you want to pay?</legend>${cfg.methods.map((m, i) => `<label class="flex items-center gap-2 bg-surface-container-low rounded-lg px-3 py-2"><input type="radio" name="method" value="${esc(m.id)}" ${i === 0 ? "checked" : ""}> ${esc(m.label)}</label>`).join("")}</fieldset>
        <p id="err" class="text-error font-body-sm text-body-sm" role="alert"></p>
        <button id="pay" class="h-12 bg-secondary hover:bg-on-secondary-container text-white rounded-lg font-label-md text-label-md">Place order</button></form>`);
    api("/shop/quote", { method: "POST", body: JSON.stringify({ items: cart.map((l) => ({ id: l.id, qty: l.qty })), currency: cur }) }, 20000).then((q) => { $("#qs").textContent = money(q.subtotal, q.currency); $("#qh").textContent = Number(q.shipping) ? money(q.shipping, q.currency) : "Free"; $("#qt").textContent = money(q.total, q.currency); }).catch(() => {});
    $("#cof").addEventListener("submit", async (e) => {
      e.preventDefault(); const f = Object.fromEntries(new FormData(e.target)); const b = $("#pay"), er = $("#err"); er.textContent = "";
      b.disabled = true; b.textContent = "Please wait... (the server may be waking up, up to a minute)";
      try {
        const r = await api("/shop/orders", { method: "POST", body: JSON.stringify({ ...f, currency: cur, items: cart.map((l) => ({ id: l.id, qty: l.qty })) }) });
        cart = []; save(); renderCart();
        try { localStorage.setItem("last", JSON.stringify({ n: r.number, t: r.token })); } catch {}
        if (r.method === "razorpay") return razor(r, f);
        if ((r.method === "stripe" || r.method === "paypal") && r.pay && r.pay.url) { b.textContent = "Taking you to the secure payment page..."; location.href = r.pay.url; return; }
        payScreen(r);
      } catch (x) { er.textContent = x.message; b.disabled = false; b.textContent = "Try again"; }
    });
  }
  const link = (t) => `<a class="text-secondary underline break-all" href="/#track=${esc(t)}">${esc(location.origin)}/#track=${esc(t)}</a>`;
  function qr(el, text) {
    try { const q = window.qrcode(0, "M"); q.addData(text); q.make(); el.innerHTML = q.createSvgTag({ cellSize: 4, margin: 2, scalable: true }); el.firstChild.setAttribute("class", "w-44 h-44"); }
    catch { el.textContent = ""; }
  }
  function copyBtn(v) { return `<button data-copy="${esc(v)}" class="underline text-secondary font-body-sm text-body-sm">Copy</button>`; }
  function payBody(r) {   // what to show while the order waits for payment
    const p = r.pay || {};
    if (r.method === "upi") return `<p>Pay <b>${esc(r.symbol)}${esc(r.total)}</b> to <b>${esc(p.vpa)}</b> ${copyBtn(p.vpa)}</p><div id="qr" class="my-2 flex justify-center"></div>
      <a href="${esc(p.link)}" class="inline-block h-10 leading-10 px-4 bg-secondary text-white rounded-lg">Open UPI app</a><p class="text-on-surface-variant mt-2">${esc(p.note || "")}</p>
      <form id="utrf" class="flex gap-2 mt-2"><input name="utr" placeholder="UTR / transaction id" class="flex-1 h-10 px-3 rounded-lg bg-surface-container-low"><button class="h-10 px-3 bg-primary-container text-white rounded-lg">Send</button></form><p id="utrm" class="text-secondary"></p>`;
    return `<p class="whitespace-pre-line text-on-surface-variant">${esc(p.note || "")}</p>`;
  }
  function payScreen(r) {
    openModal(`${closeBtn}<div class="py-space-md"><h3 class="font-headline-md text-headline-md">Order ${esc(r.number)} placed</h3><p class="text-on-surface-variant mb-2">Waiting for your payment of ${esc(r.symbol)}${esc(r.total)}.</p>${payBody(r)}
      <p class="mt-3 font-body-sm text-body-sm">Keep this link to see your order any time:</p>${link(r.token)}<p id="paid" class="mt-3 font-label-md text-label-md text-secondary"></p></div>`);
    if (r.method === "upi") qr($("#qr"), r.pay.link);
    const u = $("#utrf"); if (u) u.addEventListener("submit", async (e) => { e.preventDefault(); try { await api(`/shop/orders/${encodeURIComponent(r.token)}/utr`, { method: "POST", body: JSON.stringify({ utr: new FormData(u).get("utr") }) }); $("#utrm").textContent = "Thanks! We will confirm once the money shows in our account."; } catch (x) { $("#utrm").textContent = x.message; } });
    watch(r.token);
  }
  function watch(token) {   // checks every 10 s (cheap) and shows a thank-you as soon as the payment lands
    clearInterval(watch.t); let n = 0;
    watch.t = setInterval(async () => {
      if (modal.hidden || ++n > 90) return clearInterval(watch.t);
      try { const r = await api(`/shop/track?ref=${encodeURIComponent(token)}`, {}, 15000); if (r.status === "paid") { clearInterval(watch.t); const el = $("#paid"); if (el) el.textContent = "Payment received. Thank you! We are preparing your order."; } } catch {}
    }, 10000);
  }
  function done(r) {
    cart = []; save(); renderCart();
    openModal(`${closeBtn}<div class="text-center py-space-md"><span class="material-symbols-outlined text-5xl text-secondary">check_circle</span><h3 class="font-headline-md text-headline-md mt-2">Order ${esc(r.number)} confirmed</h3>
      <p class="mt-2 text-on-surface-variant">Payment received. We are preparing your order.</p><p class="mt-3 font-body-sm text-body-sm">Save this link to see your order status any time:</p>${link(r.token)}</div>`);
  }
  function loadRzp() { return new Promise((ok, no) => { if (window.Razorpay) return ok(); const s = document.createElement("script"); s.src = "https://checkout.razorpay.com/v1/checkout.js"; s.onload = ok; s.onerror = () => no(new Error("Could not load the payment window.")); document.head.appendChild(s); }); }
  async function razor(r, f) {
    try {
      await loadRzp();
      new window.Razorpay({ key: r.razorpay.key, amount: r.razorpay.amount, currency: r.razorpay.currency, order_id: r.razorpay.order_id, name: cfg.name, prefill: { name: f.name, email: f.email, contact: f.phone },
        handler: async (resp) => { try { await api(`/shop/orders/${encodeURIComponent(r.token)}/verify`, { method: "POST", body: JSON.stringify(resp) }); done(r); } catch (x) { openModal(`${closeBtn}<p class="text-error">${esc(x.message)}</p><p class="mt-2">Order number: <b>${esc(r.number)}</b></p>`); } },
        modal: { ondismiss: () => { const b = $("#pay"); if (b) { b.disabled = false; b.textContent = "Pay again"; } } } }).open();
    } catch (x) { $("#err").textContent = x.message; const b = $("#pay"); b.disabled = false; b.textContent = "Try again"; }
  }
  function track(pref = "", pemail = "") {
    let last = {}; try { last = JSON.parse(localStorage.getItem("last") || "{}"); } catch {}
    openModal(`${closeBtn}<h3 class="font-headline-md text-headline-md mb-space-md">Track your order</h3><form id="trf" class="grid gap-space-sm">
      ${field("ref", "Order number or tracking link code", `value="${esc(pref || last.n || "")}" placeholder="W1001"`)}<label class="block"><span class="font-label-md text-label-md">Email on the order</span><input name="email" type="email" value="${esc(pemail)}" class="mt-1 w-full h-10 px-3 rounded-lg bg-surface-container-low"></label>
      <button class="h-11 bg-primary-container text-white rounded-lg font-label-md text-label-md">Check status</button></form><div id="tr" class="mt-space-md"></div>`);
    const run = async (ref, email) => {
      const el = $("#tr"); el.innerHTML = '<div class="skeleton h-16 rounded-lg"></div>';
      try { const r = await api(`/shop/track?ref=${encodeURIComponent(ref)}&email=${encodeURIComponent(email)}`);
        el.innerHTML = `<div class="bg-surface-container-low rounded-lg p-space-md"><div class="font-label-md text-label-md">Order ${esc(r.number)}: <b>${esc(r.stage)}</b></div><button data-help="${esc(r.number)}" class="underline text-secondary font-body-sm text-body-sm">Problem with this order?</button>${r.status === "pending" && r.pay ? `<div class="mt-2">${payBody({ ...r, symbol: r.symbol })}</div>` : ""}${(r.tracking || []).map((t) => `<div class="font-body-sm text-body-sm mt-1">${esc(t.status)} ${t.number ? "· " + esc(t.carrier) + " " + esc(t.number) : ""}</div>`).join("")}</div>`;
      } catch (x) { el.innerHTML = `<p class="text-error font-body-sm text-body-sm">${esc(x.message)}</p>`; }
    };
    $("#trf").addEventListener("submit", (e) => { e.preventDefault(); const f = Object.fromEntries(new FormData(e.target)); run(f.ref, f.email); });
    if (pref && pref.length > 12) run(pref, "");
  }

  document.addEventListener("click", (e) => {
    const cp = e.target.closest("[data-copy]"); if (cp) { navigator.clipboard && navigator.clipboard.writeText(cp.dataset.copy).then(() => toast("Copied")); return; }
    const t = e.target.closest("[data-wish],[data-share],[data-zoom],[data-more],[data-cartopen],[data-clear],[data-review],[data-help],[data-add],[data-open],[data-va],[data-cat],[data-inc],[data-dec],[data-rm],[data-close]"); if (!t) return;
    const d = t.dataset;
    if (d.wish) { const id = +d.wish; if (wish.has(id)) wish.delete(id); else wish.add(id); saveW(); toast(wish.has(id) ? "Saved for later" : "Removed from saved");
      if (modal.hidden) renderShop(); else { t.textContent = wish.has(id) ? "♥ Saved" : "♡ Save"; renderShop(); } }
    else if (d.share) { const url = location.origin + location.pathname + "#p=" + d.share, p0 = products.find((x) => x.id === +d.share);
      if (navigator.share) navigator.share({ title: p0 ? p0.title : cfg.name, url }).catch(() => {}); else if (navigator.clipboard) navigator.clipboard.writeText(url).then(() => toast("Link copied")); }
    else if (d.zoom) openModal(`${closeBtn}<img src="${esc(d.zoom)}" alt="" style="width:100%;border-radius:8px">`);
    else if ("more" in d) { maxItems += 24; renderShop(); }
    else if ("cartopen" in d) openCart();
    else if ("clear" in d) { cat = "All"; query = ""; sort = ""; pmin = pmax = ""; stockOnly = false; $("#q").value = $("#qm").value = ""; renderShop(); }
    else if (d.review) reviewForm(+d.review);
    else if ("help" in d) help({ order: d.help });
    else if (d.add) { add(+d.add, d.qtyel ? Math.max(1, Math.floor(+$(d.qtyel).value) || 1) : 1); if (d.then === "cart") openCart(); }
    else if (d.open) product(+d.open);
    else if ("va" in d) product(+d.pid, d.va, d.vb || "");
    else if (d.cat) { cat = d.cat; renderShop(); }
    else if (d.inc) add(+d.inc, 1); else if (d.dec) add(+d.dec, -1);
    else if (d.rm) { cart = cart.filter((l) => l.id !== +d.rm); renderCart(); }
    else if ("close" in d) closeAll();
  });
  ov.addEventListener("click", closeAll); document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeAll(); else if (e.key === "/" && !/^(INPUT|TEXTAREA|SELECT)$/.test((e.target.tagName || ""))) { e.preventDefault(); $("#q").focus(); } });
  document.addEventListener("change", (e) => {
    const t = e.target;
    if (t.matches("[data-sortsel]")) { sort = t.value; renderShop(); }
    else if (t.matches("[data-pmin]")) { pmin = t.value; renderShop(); }
    else if (t.matches("[data-pmax]")) { pmax = t.value; renderShop(); }
    else if (t.matches("[data-stock]")) { stockOnly = t.checked; renderShop(); }
  });
  window.addEventListener("storage", (e) => { if (e.key === "cart") { cart = load(); renderCart(); } });   // cart stays in step across tabs
  $("#cur").addEventListener("change", (e) => { cur = e.target.value; try { localStorage.setItem("cur", cur); } catch {} renderHead(); renderShop(); renderCart(); });
  $("#langb").addEventListener("click", () => { const l = lang === "hi" ? "en" : "hi"; try { localStorage.setItem("lang", l); } catch {} applyLang(l); });
  $("#cartb").onclick = openCart; $("#gocheck").onclick = checkout; $("#trackb").onclick = () => track();
  function setQ(v) { query = v; for (const i of ["#q", "#qm"]) if ($(i).value !== v) $(i).value = v; renderShop(); }
  let qt;
  for (const [f, i] of [["#searchf", "#q"], ["#searchm", "#qm"]]) { $(f).addEventListener("submit", (e) => { e.preventDefault(); setQ($(i).value); $("#shop").scrollIntoView(); }); $(i).addEventListener("input", (e) => { clearTimeout(qt); const v = e.target.value; qt = setTimeout(() => setQ(v), 150); }); }
  $("#subf").addEventListener("submit", async (e) => { e.preventDefault(); try { await api("/shop/subscribe", { method: "POST", body: JSON.stringify({ email: new FormData(e.target).get("email") }) }); e.target.reset(); toast("Subscribed. Thank you!"); } catch (x) { toast(x.message); } });

  async function start() {
    $("#grid").insertAdjacentHTML("beforebegin", '<p id="rescount" class="font-body-sm text-body-sm text-on-surface-variant mb-space-sm" aria-live="polite"></p>');
    $("#grid").insertAdjacentHTML("afterend", '<div id="more" class="text-center mt-space-lg"></div>');
    $("#empty").insertAdjacentHTML("afterend", '<section id="recent" class="mt-space-xl"></section>');
    document.body.insertAdjacentHTML("beforeend", '<button id="totop" hidden aria-label="Back to top" style="position:fixed;right:16px;bottom:76px;z-index:45;width:44px;height:44px;border-radius:9999px;background:#111;color:#fff;font-size:20px;box-shadow:0 2px 8px rgba(0,0,0,.3)">↑</button>');
    $("#totop").onclick = () => window.scrollTo({ top: 0, behavior: "smooth" });
    window.addEventListener("scroll", () => { $("#totop").hidden = window.scrollY < 800; }, { passive: true });
    $("#grid").innerHTML = Array.from({ length: 5 }, () => '<div class="skeleton rounded-xl aspect-[3/4]"></div>').join("");
    try { cfg = { ...cfg, ...(await api("/shop/config" + Q, {}, 20000)) }; } catch {}
    let saved = ""; try { saved = localStorage.getItem("cur") || ""; } catch {}
    cur = cfg.rates[saved] ? saved : cfg.currency;
    let savedLang = ""; try { savedLang = localStorage.getItem("lang") || ""; } catch {}
    applyLang(savedLang);
    renderHead();
    try { products = (await api("/shop/products" + Q, {}, 20000)).products; } catch { $("#grid").innerHTML = ""; $("#empty").hidden = false; $("#empty").textContent = "Could not load products. Please refresh."; }
    indexVariants(); renderShop(); renderCart();
    const pp = new URLSearchParams(location.search).get("pp");
    if (pp) {   // back from PayPal: the server captures the payment itself, then we show the thank-you
      history.replaceState(null, "", location.pathname);
      openModal(`${closeBtn}<p class="py-space-md">Confirming your PayPal payment...</p>`);
      try { const r = await api(`/shop/orders/${encodeURIComponent(pp)}/paypal`, { method: "POST", body: "{}" }, 30000); done({ number: r.number, token: pp }); }
      catch (x) { openModal(`${closeBtn}<p class="text-error">${esc(x.message)}</p>`); }
    }
    const pm = location.hash.match(/^#p=(\d+)$/); if (pm && products.some((x) => x.id === +pm[1])) product(+pm[1]);
    const m = location.hash.match(/^#track=(.+)$/); if (m) track(decodeURIComponent(m[1]));
    const tk = location.hash.match(/^#ticket=(.+)$/); if (tk) ticket(decodeURIComponent(tk[1]));
  }
  start();
})();
