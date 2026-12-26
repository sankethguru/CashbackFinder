// Theme engine: page colours and background art follow your cards (see Settings → Theme).
// Needs common.js (CARDS, cardFace). Colours fade via the @property declarations in app.css.
const Theme = (() => {
  let cfg = { art: "auto", art_cards: [], color_mode: "cards", fixed_color: "#8b5cf6", follow_filter: true };
  let order = [];
  const bgKey = () => ($(".bg .layer:last-child") || {}).dataset?.key || "";

  // ---------------------------------------------------------------- colour maths
  function hexToHsl(hex) {
    const n = parseInt(hex.slice(1), 16), r = (n >> 16 & 255) / 255, g = (n >> 8 & 255) / 255, b = (n & 255) / 255;
    const max = Math.max(r, g, b), min = Math.min(r, g, b), l = (max + min) / 2;
    if (max === min) return { h: 0, s: 0, l };
    const d = max - min, s = l > .5 ? d / (2 - max - min) : d / (max + min);
    const h = max === r ? (g - b) / d + (g < b ? 6 : 0) : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
    return { h: h * 60, s, l };
  }
  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  const hsla = (h, s, l, a = 1) => `hsla(${h.toFixed(0)}, ${(s * 100).toFixed(0)}%, ${(l * 100).toFixed(0)}%, ${a})`;
  // Text-safe accent on the dark page: keep the card's hue, lift lightness; greys/blacks fall back to soft violet
  function accent(hex, l = .72) {
    const c = hexToHsl(hex);
    if (c.s < .12) return hsla(262, .55, l);
    return hsla(c.h, clamp(c.s, .5, .9), l);
  }
  function glow(hex, l, a) {
    const c = hexToHsl(hex);
    return c.s < .12 ? hsla(262, .3, l, a) : hsla(c.h, clamp(c.s, .35, .85), l, a);
  }
  function shift(hex, deg) {
    const c = hexToHsl(hex), h = (c.h + deg) % 360;
    // back to hex via canvas-free maths
    const f = n => { const k = (n + h / 30) % 12, a = c.s * Math.min(c.l, 1 - c.l);
      return Math.round(255 * (c.l - a * Math.max(-1, Math.min(k - 3, 9 - k, 1)))).toString(16).padStart(2, "0"); };
    return `#${f(0)}${f(8)}${f(4)}`;
  }

  // ---------------------------------------------------------------- which cards drive the look
  const byId = id => Object.values(CARDS).find(c => c.id === id);
  const pal = n => (CARDS[n] && CARDS[n].palette && CARDS[n].palette.length) ? CARDS[n].palette : [cardColor(n)];
  const hasImg = n => !!cardImg(n);

  function artCards(focus) {
    if (cfg.art === "none") return [];
    if (focus && cfg.follow_filter) return [focus];
    if (cfg.art === "chosen") return cfg.art_cards.map(byId).filter(Boolean).map(c => c.card || c.name);
    const withImg = order.filter(hasImg);
    return (withImg.length ? withImg : order).slice(0, 2);
  }

  function colourCards(focus) {
    if (focus && cfg.follow_filter) return [focus];
    if (cfg.art === "chosen") return artCards(null);
    return order.slice(0, 3);
  }

  function colours(focus) {
    if (cfg.color_mode === "fixed") {
      const f = cfg.fixed_color;
      return [f, shift(f, 40), f];
    }
    const names = colourCards(focus);
    if (!names.length) return null;
    const p0 = pal(names[0]);
    const c1 = p0[0];
    const c2 = names[1] ? pal(names[1])[0] : (p0[1] || shift(c1, 40));
    const c3 = names[2] ? pal(names[2])[0] : (names[1] ? c1 : (p0[1] || c1));
    return [c1, c2, c3];
  }

  // ---------------------------------------------------------------- apply
  function setColours(focus) {
    const c = colours(focus);
    const root = document.documentElement.style;
    if (!c) { ["--violet", "--accent2", "--g1", "--g2", "--g3"].forEach(v => root.removeProperty(v)); return; }
    root.setProperty("--violet", accent(c[0]));
    root.setProperty("--accent2", accent(c[1], .68));
    root.setProperty("--g1", glow(c[0], .42, .38));
    root.setProperty("--g2", glow(c[1], .5, .16));
    root.setProperty("--g3", glow(c[2], .4, .2));
  }

  function setArt(focus) {
    const bg = $(".bg"); if (!bg) return;
    const names = artCards(focus);
    const slots = names.length === 1 ? [names[0], names[0]] : names.slice(0, 3);
    const key = slots.map(n => cardImg(n) || `gen:${n}:${cardColor(n)}`).join("|");
    if (key === bgKey()) return;
    const layer = document.createElement("div");
    layer.className = "layer"; layer.dataset.key = key; layer.style.opacity = "0";
    layer.innerHTML = slots.map((n, i) => `<div class="face ${"abc"[i]}">${cardFace(n)}</div>`).join("");
    const old = [...bg.querySelectorAll(".layer")];
    bg.appendChild(layer);
    requestAnimationFrame(() => requestAnimationFrame(() => {
      layer.style.opacity = "1";
      old.forEach(o => { o.style.opacity = "0"; setTimeout(() => o.remove(), 950); });
    }));
  }

  return {
    init(themeCfg, cardOrder) { if (themeCfg) cfg = { ...cfg, ...themeCfg }; if (cardOrder) order = cardOrder; },
    apply(focus = "") { setColours(focus || null); setArt(focus || null); },
    get config() { return { ...cfg }; },
  };
})();
