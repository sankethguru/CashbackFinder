// Helpers shared by the search and settings pages
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const MON = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
const fmtDate = d => /^\d{4}-\d{2}-\d{2}$/.test(d||"") ? `${+d.slice(8)} ${MON[+d.slice(5,7)-1]} ${d.slice(0,4)}` : (d||"");
const fmtWhen = iso => { if (!iso) return ""; const d = new Date(iso);
  return `${d.getDate()} ${MON[d.getMonth()]}, ${String(d.getHours()).padStart(2,"0")}:${String(d.getMinutes()).padStart(2,"0")}`; };
const ago = iso => { const s = (Date.now() - new Date(iso)) / 1000;
  if (s < 90) return "just now"; if (s < 5400) return Math.round(s/60) + " min ago";
  if (s < 129600) return Math.round(s/3600) + " h ago"; return Math.round(s/86400) + " days ago"; };
const pctLabel = e => e.cashback_pct != null ? `${+e.cashback_pct}%` : (e.cashback_raw || "—");
const fmtSize = b => b > 1048576 ? (b/1048576).toFixed(1) + " MB" : Math.max(1, Math.round(b/1024)) + " KB";

// Card profiles (name, image, colour) come from the server; call setCards() with /api/status cards
const CARDS = {};
function setCards(list) { (list || []).forEach(c => { CARDS[c.card || c.name] = c; }); }
const cardName = n => n || "";
const cardImg = n => (CARDS[n] && (CARDS[n].image || CARDS[n].image_url)) || null;
const cardColor = n => (CARDS[n] && CARDS[n].color) || "#3b2a6b";
const initials = n => (n || "?").split(/\s+/).filter(w => /[a-z0-9]/i.test(w)).slice(0, 3).map(w => w[0].toUpperCase()).join("");
// Full-size card face: the uploaded image, or a generated placeholder in the card's colour
function cardFace(n) {
  const img = cardImg(n);
  if (img) return `<img src="${esc(img)}" alt="">`;
  return `<span class="gen" style="--c:${esc(cardColor(n))}"><span class="chip"></span><span class="gname2">${esc(n)}</span></span>`;
}
const mini = n => cardImg(n) ? `<img class="mini" src="${esc(cardImg(n))}" alt="">`
  : `<span class="mini gen-mini" style="--c:${esc(cardColor(n))}">${esc(initials(n).slice(0, 2))}</span>`;

const store = {   // per-browser conveniences only; the page works without them
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch {} },
};

async function api(path, opts = {}) {
  const r = await fetch(path, opts);
  let body = null;
  try { body = await r.json(); } catch {}
  if (r.status === 413 && !(body && body.detail)) throw new Error("That file is too large for this server. Try a smaller file (under 4 MB).");
  if (!r.ok) throw new Error((body && body.detail) || `Request failed (${r.status})`);
  return body;
}
