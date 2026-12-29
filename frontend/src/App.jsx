import { Component, useState, useEffect, useRef, useCallback } from "react";

const BASE_URL = import.meta.env.BASE_URL;
// <site>/preview/ is the editor's view: the same app over preview/ data, which
// includes boards still hidden from the public site (engine.visibility).
const IS_PREVIEW = typeof window !== "undefined"
  && /\/preview\/(index\.html)?$/.test(window.location.pathname);
const DATA_URL = BASE_URL + (IS_PREVIEW ? "preview/" : "");

// What a reader did, reported to whichever analytics the instance names.
//   analytics.host_origin: the tracker sits in a frame on the newsroom's page,
//     which already runs the newsroom's analytics. The event is handed to that
//     page (and to no other) and a few lines of script there pass it on
//     (docs/host-analytics.md). Nothing is loaded and no cookie is set in the
//     frame. Opened on its own address, the tracker reports nothing.
//   analytics.plausible_domain: Plausible's script, loaded at boot. Each event
//     name must be added as a Goal in Plausible to show in its reports.
let HOST_ORIGIN = null;
function track(event, props) {
  try {
    if (typeof window === "undefined") return;
    if (HOST_ORIGIN && window.parent !== window) {
      window.parent.postMessage({ type: "gavel-event", event, props: props || {} }, HOST_ORIGIN);
    }
    if (typeof window.plausible === "function") {
      window.plausible(event, props ? { props } : undefined);
    }
  } catch (e) { /* analytics must never break the UI */ }
}

// ─── Runtime configuration ───────────────────────────────────────────────────
// Everything below is populated exactly once by _applyConfig() after
// instance.json + data/*.json resolve. The <Tracker> component tree only
// mounts after that, so every reference sees fully-built config. Theme colors
// and fonts flow through CSS custom properties set on <html>, so the same
// constants work in inline styles and the <style> block alike.

// The theme's primary, deepened where needed so it reads as text on the page
// background and carries white text (WCAG AA, 4.5:1). See _readable.
const TEAL  = "var(--primary-readable)";
const CREAM = "var(--background)";
const INK   = "var(--ink)";
const RULE  = "var(--divider)";

const FONT_DISPLAY        = "var(--font-display)";
const FONT_DISPLAY_NARROW = "var(--font-display-narrow)";
const FONT_HEADLINE       = "var(--font-headline)";
const FONT_BODY           = "var(--font-body)";
const FONT_DATA           = "var(--font-data)";

let INSTANCE      = null; // instance.json "instance" block
let THEME         = null; // instance.json "theme" block
let SPONSOR       = null; // sponsor block + computed mailto body; null = no strip
let JURISDICTIONS = [];   // instance.json "jurisdictions" array
let MEETINGS      = [];   // data/meetings.json (newest first)
let UPCOMING      = {};   // data/upcoming.json (keyed by jurisdiction key)

let PARTS_BY_ID   = {};   // meeting id -> all parts of that meeting (sorted), for meetings with 2+ parts
// Meetings as readers count them: all parts of a meeting share one array.
let MEETING_COUNT = 0;
let NEW_COUNT     = 0;

let SOURCE_CONFIG          = {};
let COMMITTEE_STYLES       = {};
let _COMMITTEE_STYLES_NORM = {};
let FILTER_OPTIONS         = []; // "All Sources" first, then one per jurisdiction
let ISSUES                 = []; // instance.json `issues`: [{key, label, about}]
let GROUPS                 = []; // [{name, keys}]: boards by kind of body, in display order
let GROUP_OF               = {}; // board key -> its group's name
let CAL_URLS               = {}; // FULL CALENDAR(S) destination per source filter

// Raw hex mirror of the ink token — the filter chips build "#RRGGBB15" alpha
// tints by string concatenation, which CSS variables can't do.
let INK_RAW       = "#111";
// Production hardcoded #1a5c57 under the header band; config derives it by
// darkening primary_dark by a fixed 0.70 factor (#3e847a → #2b5c55 for WPR).
let HEADER_BORDER = "#000";
// Build timestamp (vite define) formatted in the instance timezone during
// _applyConfig — CI rebuilds on every pipeline run, so a stale stamp means
// the pipeline has stopped.
let BUILD_STAMP   = "";
// The "How this works" page (engine.about), written beside the meeting pages
// when the instance has them; "" when it has none.
let ABOUT_URL     = "";
// The email service's sign-up form for meeting alerts (instance.json
// alerts.signup_url). No link is shown without one.
let ALERTS_URL    = "";
let TITLE_LINE_1  = "";
let TITLE_LINE_2  = "";
let GOV_COUNT_WORD = "";

// Mirrors PORTAL_ADAPTERS in engine/config.py.
const _PORTAL_ADAPTERS = ["civicclerk", "legistar", "primegov"];

const _NUMBER_WORDS = ["zero", "one", "two", "three", "four", "five", "six",
  "seven", "eight", "nine", "ten", "eleven", "twelve"];

function _darkenHex(hex, factor) {
  const n = (hex || "").replace("#", "");
  if (n.length !== 6) return hex;
  const c = (i) => Math.max(0, Math.min(255, Math.round(parseInt(n.slice(i, i + 2), 16) * factor)));
  return "#" + [c(0), c(2), c(4)].map(v => v.toString(16).padStart(2, "0")).join("");
}

// WCAG 2 relative luminance of "#rgb" / "#rrggbb"; null for anything else.
function _luminance(hex) {
  let n = (hex || "").trim().replace("#", "");
  if (/^[0-9a-f]{3}$/i.test(n)) n = n.replace(/./g, "$&$&");
  if (!/^[0-9a-f]{6}$/i.test(n)) return null;
  const lin = (i) => {
    const v = parseInt(n.slice(i, i + 2), 16) / 255;
    return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
  };
  return 0.2126 * lin(0) + 0.7152 * lin(2) + 0.0722 * lin(4);
}

// WCAG contrast ratio (1 to 21) of two hex colours; null if either isn't hex.
function _contrast(a, b) {
  const la = _luminance(a), lb = _luminance(b);
  if (la === null || lb === null) return null;
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

// `hex`, darkened in small steps until it has `min` contrast against `bg`.
// A theme's primary or a board's accent is chosen as a brand colour, not as a
// text colour: a light teal that looks right as a masthead fails as 11px text
// on cream and under white labels. The hue is kept; only the depth changes,
// and a colour that already passes comes back untouched.
const AA_TEXT = 4.5;
function _readable(hex, bg, min = AA_TEXT) {
  let out = hex;
  for (let i = 0; i < 60; i++) {
    const ratio = _contrast(out, bg);
    if (ratio === null || ratio >= min) return out;
    out = _darkenHex(out, 0.97);
  }
  return out;
}

// Initials for a jurisdiction drawn without a logo image: its `monogram`
// (1-3 characters) when set, else the first letter of each of the first two
// words of its chip label after a leading "City of" / "Village of" /
// "Town of" / "County of" ("Village of Rib Mountain" → "RM", "Mosinee" → "M").
function _monogramText(j) {
  const set = typeof j.monogram === "string" ? j.monogram.trim() : "";
  if (set) return Array.from(set).slice(0, 3).join("");
  return (j.filter_label || j.name || "").trim()
    .replace(/^(city|village|town|county)\s+of\s+/i, "")
    .split(/\s+/)
    .map(w => (w.match(/[\p{L}\p{N}]/u) || [""])[0])
    .filter(Boolean).slice(0, 2).join("").toUpperCase();
}

function _isMonoFont(name) {
  return !name || name.trim().toLowerCase() === "monospace";
}

// Google Fonts stylesheet URL from the theme's three faces. Weights mirror the
// link production shipped: display plain, headline wght 400;700;800, body
// ital+wght 0,400;0,600;1,400. "monospace" entries are skipped (system font).
function _googleFontsHref(theme) {
  const enc = (name) => name.trim().replace(/\s+/g, "+");
  const families = [];
  if (!_isMonoFont(theme.font_display))  families.push(`family=${enc(theme.font_display)}`);
  if (!_isMonoFont(theme.font_headline)) families.push(`family=${enc(theme.font_headline)}:wght@400;700;800`);
  if (!_isMonoFont(theme.font_body))     families.push(`family=${enc(theme.font_body)}:ital,wght@0,400;0,600;1,400`);
  if (!families.length) return null;
  return `https://fonts.googleapis.com/css2?${families.join("&")}&display=swap`;
}

// Append a <head> element once (React 18 StrictMode runs the boot effect twice
// in dev; injection must be idempotent).
function _injectOnce(id, create) {
  if (document.getElementById(id)) return;
  const el = create();
  el.id = id;
  document.head.appendChild(el);
}

function _applyConfig(config, meetings, upcoming) {
  // Fail loud on structurally-invalid config — no defaults, no partial boots.
  if (!config || !config.instance || !config.theme ||
      !Array.isArray(config.jurisdictions) || config.jurisdictions.length === 0) {
    throw new Error("instance.json (missing required instance/theme/jurisdictions blocks)");
  }
  INSTANCE      = config.instance;
  THEME         = config.theme;
  JURISDICTIONS = config.jurisdictions;
  ISSUES        = Array.isArray(config.issues) ? config.issues : [];
  ALERTS_URL    = (config.alerts && typeof config.alerts.signup_url === "string" && config.alerts.signup_url) || "";
  // A meeting or an upcoming list from a board that isn't in instance.json
  // has no name, color or avatar to draw with, and one such record used to
  // blank the whole page. It is left out and the rest is shown.
  const known = new Set(JURISDICTIONS.map(j => j.key));
  const listed = Array.isArray(meetings) ? meetings : [];
  MEETINGS      = listed.filter(m => m && known.has(m.source));
  UPCOMING      = Object.fromEntries(Object.entries(upcoming || {}).filter(([key]) => known.has(key)));
  if (MEETINGS.length !== listed.length) {
    console.warn(`${listed.length - MEETINGS.length} meeting(s) from a board that is not in instance.json were left out.`);
  }

  PARTS_BY_ID   = _groupParts(MEETINGS);
  MEETING_COUNT = new Set(MEETINGS.map(m => PARTS_BY_ID[m.id] || m)).size;
  NEW_COUNT     = new Set(MEETINGS.filter(m => m.badge).map(m => PARTS_BY_ID[m.id] || m)).size;

  // Theme tokens → CSS custom properties on the root element.
  const root = document.documentElement;
  root.style.setProperty("--primary",      THEME.primary);
  root.style.setProperty("--primary-readable", _readable(THEME.primary, THEME.background));
  root.style.setProperty("--primary-dark", THEME.primary_dark);
  root.style.setProperty("--background",   THEME.background);
  root.style.setProperty("--ink",          THEME.ink);
  root.style.setProperty("--divider",      THEME.divider);
  root.style.setProperty("--font-display",
    _isMonoFont(THEME.font_display) ? "sans-serif" : `'${THEME.font_display}', sans-serif`);
  root.style.setProperty("--font-display-narrow",
    _isMonoFont(THEME.font_display) ? "'Arial Narrow', sans-serif" : `'${THEME.font_display}', 'Arial Narrow', sans-serif`);
  root.style.setProperty("--font-headline",
    _isMonoFont(THEME.font_headline) ? "Georgia, serif" : `'${THEME.font_headline}', Georgia, serif`);
  root.style.setProperty("--font-body",
    _isMonoFont(THEME.font_body) ? "Georgia, serif" : `'${THEME.font_body}', Georgia, serif`);
  root.style.setProperty("--font-data",
    _isMonoFont(THEME.font_data) ? "monospace" : `'${THEME.font_data}', monospace`);
  document.body.style.fontFamily = "var(--font-body)";

  INK_RAW       = THEME.ink;
  ABOUT_URL     = config.seo && config.seo.pages_base_url ? BASE_URL + "about/" : "";
  HEADER_BORDER = _darkenHex(THEME.primary_dark, 0.7);

  // Web fonts (production shipped these as static tags in index.html).
  const fontsHref = _googleFontsHref(THEME);
  if (fontsHref) {
    _injectOnce("gavel-fonts-preconnect-g", () => {
      const l = document.createElement("link");
      l.rel = "preconnect"; l.href = "https://fonts.googleapis.com";
      return l;
    });
    _injectOnce("gavel-fonts-preconnect-s", () => {
      const l = document.createElement("link");
      l.rel = "preconnect"; l.href = "https://fonts.gstatic.com"; l.crossOrigin = "";
      return l;
    });
    _injectOnce("gavel-fonts", () => {
      const l = document.createElement("link");
      l.rel = "stylesheet"; l.href = fontsHref;
      return l;
    });
  }

  document.title = `${INSTANCE.name} — ${INSTANCE.newsroom}`;

  try {
    BUILD_STAMP = new Date(__BUILD_DATE__).toLocaleString("en-US", {
      timeZone: INSTANCE.timezone || "UTC",
      month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
      timeZoneName: "short",
    });
  } catch {
    BUILD_STAMP = "";
  }
  let themeColor = document.querySelector('meta[name="theme-color"]');
  if (!themeColor) {
    themeColor = document.createElement("meta");
    themeColor.name = "theme-color";
    document.head.appendChild(themeColor);
  }
  themeColor.content = THEME.primary_dark;

  // Parity-soak deployments must never compete with the production tracker in
  // search: robots.txt already disallows crawling, and this covers the SPA
  // shell itself. Turns off automatically when seo.noindex flips at cutover.
  if ((config.seo && config.seo.noindex) || IS_PREVIEW) {
    _injectOnce("gavel-noindex", () => {
      const m = document.createElement("meta");
      m.name = "robots";
      m.content = "noindex, nofollow";
      return m;
    });
  }

  // Analytics (see track). The editor's preview is not readership: it
  // reports nothing.
  HOST_ORIGIN = (!IS_PREVIEW && config.analytics && config.analytics.host_origin) || null;
  const plausibleDomain = config.analytics && config.analytics.plausible_domain;
  if (plausibleDomain && !IS_PREVIEW) {
    window.plausible = window.plausible || function () {
      (window.plausible.q = window.plausible.q || []).push(arguments);
    };
    _injectOnce("gavel-plausible", () => {
      const s = document.createElement("script");
      s.defer = true;
      s.setAttribute("data-domain", plausibleDomain);
      s.src = "https://plausible.io/js/script.js";
      return s;
    });
  }

  SOURCE_CONFIG = {};
  for (const j of JURISDICTIONS) {
    const accent = _readable(j.accent, THEME.background);
    SOURCE_CONFIG[j.key] = {
      label:   j.name,
      short:   j.short,
      accent,
      channel: (j.video && j.video.channel_url) || j.calendar_url,
      // Portal-first jurisdictions have no recordings: their agenda-only
      // summaries are updated from the portal's vote records, not captions.
      portalFirst: !(j.video && j.video.channel_url)
        && _PORTAL_ADAPTERS.includes(j.agendas && j.agendas.adapter),
      docHost: j.doc_host,
      // No image (or one that fails to load) and <SourceAvatar> draws the
      // monogram: initials on the accent. The initials are white unless the
      // accent is too light for white (under 3:1, WCAG AA large text); then ink.
      avatar:        j.avatar ? BASE_URL + j.avatar : null,
      monogram:      _monogramText(j),
      monogramColor: (_contrast("#ffffff", accent) ?? 21) < 3 ? THEME.ink : "#fff",
    };
  }

  // A committee's bar carries small labels in its `text` colour; where that is
  // a light colour, a bar too light for it is deepened (see _readable).
  COMMITTEE_STYLES = Object.fromEntries(
    Object.entries(config.committee_styles || {}).map(([k, v]) => {
      const lightText = (_luminance(v && v.text) ?? 1) > 0.5;
      return [k, v && lightText ? { ...v, bg: _readable(v.bg, v.text || "#ffffff") } : v];
    })
  );
  _COMMITTEE_STYLES_NORM = Object.fromEntries(
    Object.entries(COMMITTEE_STYLES).map(([k, v]) => [_normalizeCommitteeKey(k), v])
  );

  // Source filter chips for the Recent + Upcoming panels. filter_label lets an
  // instance shorten chip labels ("Wausau" vs "City of Wausau") for parity
  // with production's hand-tuned list.
  FILTER_OPTIONS = [
    { key: "all", label: "All Sources", color: INK_RAW },
    ...JURISDICTIONS.map(j => ({
      key:    j.key,
      label:  j.filter_label || j.name,
      color:  SOURCE_CONFIG[j.key].accent,
    })),
  ];

  // Boards by kind of body, for the grouped filter (SourceFilter).
  GROUP_OF = Object.fromEntries(JURISDICTIONS.map(j => [j.key, _groupOf(j)]));
  const groupNames = [...new Set(Object.values(GROUP_OF))];
  GROUPS = [...GROUP_ORDER.filter(n => groupNames.includes(n)), ...groupNames.filter(n => !GROUP_ORDER.includes(n))]
    .map(name => ({ name, keys: JURISDICTIONS.filter(j => GROUP_OF[j.key] === name).map(j => j.key) }));

  // Calendar destination follows the source filter so the link doesn't always
  // drop the reader on the first jurisdiction's site.
  CAL_URLS = { all: JURISDICTIONS[0].calendar_url };
  for (const j of JURISDICTIONS) CAL_URLS[j.key] = j.calendar_url;

  // Sponsorship CTA configuration — strip renders only when the instance
  // defines a sponsor block. Body mirrors production's inquiry template.
  if (config.sponsor && config.sponsor.email) {
    const greeting = config.sponsor.contact_name ? `Hi ${config.sponsor.contact_name},` : "Hi,";
    SPONSOR = {
      ...config.sponsor,
      body: `${greeting}\n\nI'm interested in sponsoring the ${INSTANCE.name} on ${INSTANCE.newsroom}. Could you share placement options, audience details, and pricing?\n\nThanks!`,
    };
  } else {
    SPONSOR = null;
  }

  // Big masthead title, split at the midpoint word — "Central Wisconsin
  // Meeting Tracker" yields "CENTRAL WISCONSIN" + "MEETING TRACKER".
  const words = (INSTANCE.name || "").trim().split(/\s+/).filter(Boolean);
  const mid = Math.ceil(words.length / 2);
  TITLE_LINE_1 = words.slice(0, mid).join(" ").toUpperCase();
  TITLE_LINE_2 = words.slice(mid).join(" ").toUpperCase();

  GOV_COUNT_WORD = JURISDICTIONS.length < _NUMBER_WORDS.length
    ? _NUMBER_WORDS[JURISDICTIONS.length]
    : String(JURISDICTIONS.length);
}

// Below this width the tool uses the single-column "swap" layout (full-width
// list, tap a meeting for a full-width summary, back to return) instead of the
// two-pane list+detail split. The two-pane split needs ~420px of list PLUS a
// readable detail pane, so it only looks good at genuine desktop widths. When
// the tool is embedded in a column that shares space with a sidebar (e.g. the
// Wausau Pilot page), the container is ~700px — wide enough to trip the old
// 700px breakpoint into a cramped two-pane. 960px keeps it single-column there.
const COMPACT_BREAKPOINT = 960;

function useIsMobile() {
  const [m, setM] = useState(window.innerWidth < COMPACT_BREAKPOINT);
  useEffect(() => {
    const fn = () => setM(window.innerWidth < COMPACT_BREAKPOINT);
    window.addEventListener("resize", fn);
    return () => window.removeEventListener("resize", fn);
  }, []);
  return m;
}

// Full-text search across everything a reader might remember about a meeting:
// title, committee, date, topic tags, overview, discussion items and bodies,
// action items, and public comment. The lowercase blob is built once per
// meeting and cached (data is static per page load).
const _searchBlobCache = new Map();
function _searchBlob(m) {
  let blob = _searchBlobCache.get(m.id);
  if (blob === undefined) {
    blob = [
      m.title, m.committee, m.date, m.shortDate,
      ...(m.topics || []),
      m.overview,
      ...(m.discussions || []).flatMap(d => [d.item, d.body]),
      ...(m.actionItems || []),
      m.publicComment,
    ].filter(Boolean).join(" \n ").toLowerCase();
    _searchBlobCache.set(m.id, blob);
  }
  return blob;
}
function matchSearch(m, query) {
  const q = (query || "").trim().toLowerCase();
  if (!q) return true;
  // Every whitespace-separated term must appear somewhere in the meeting.
  return q.split(/\s+/).every(term => _searchBlob(m).includes(term));
}

// Readers report errors to the newsroom's editor (instance.corrections_email;
// no link without one). The permalink is built from the page's own location,
// so it points at whichever deployment the reader is on.
function correctionMailto(m) {
  const subject = `Correction request: ${m.title} (${m.date})`;
  const body = [
    `Meeting: ${m.title}, ${m.date}`,
    `Link: ${window.location.origin}${window.location.pathname}#m/${m.id}`,
    "",
    "What's wrong, and what the record shows instead:",
    "",
  ].join("\n");
  return `mailto:${INSTANCE.corrections_email}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
}

// Closed sessions are never recorded, so "agenda only" is final for them —
// say so instead of implying a transcript is on the way.
function isClosedSession(m) {
  return /\bclosed\b/i.test(m.title || "");
}

// Multi-part meetings (one recording split across uploads: "... Pt.1",
// "... Pt.2") stay separate records, so permalinks keep working per part,
// but a reader sees one meeting: one card in the list and a part switcher in
// the detail view.
const _PART_RE = /\s*Pt\.?\s*(\d+)\s*$/i;
function _partInfo(m) {
  const t = (m.title || "").trim();
  const hit = t.match(_PART_RE);
  return hit ? { base: t.slice(0, hit.index).trim(), part: Number(hit[1]) } : { base: t, part: null };
}

function _groupParts(meetings) {
  const groups = {};
  for (const m of meetings) {
    const { base, part } = _partInfo(m);
    if (part == null) continue;
    const key = `${m.source}|${m.date}|${base.toLowerCase()}`;
    (groups[key] = groups[key] || []).push(m);
  }
  const byId = {};
  for (const parts of Object.values(groups)) {
    if (parts.length < 2) continue;
    parts.sort((a, b) => _partInfo(a).part - _partInfo(b).part);
    for (const p of parts) byId[p.id] = parts;
  }
  return byId;
}

function _minutes(duration) {
  const h = /(\d+)\s*h/.exec(duration || "");
  const m = /(\d+)\s*m/.exec(duration || "");
  return (h ? Number(h[1]) * 60 : 0) + (m ? Number(m[1]) : 0);
}

function _fmtMinutes(total) {
  const h = Math.floor(total / 60), m = total % 60;
  return h ? `${h}h ${m}m` : `${m}m`;
}

// Normalize a committee name for fuzzy lookup: lowercase, "and"↔"&",
// strip trailing "Committee"/"Commission"/"Board" since the badge already
// shows the full label.
function _normalizeCommitteeKey(s) {
  return (s || "")
    .toLowerCase()
    .replace(/\s+and\s+/g, " & ")
    .replace(/\s*(committee|commission|board)\s*$/i, "")
    .trim();
}
function getCommitteeStyle(committee) {
  return COMMITTEE_STYLES[committee]
      || _COMMITTEE_STYLES_NORM[_normalizeCommitteeKey(committee)]
      || { bg: "#555", text: "#fff" };
}

// What a summary was written from, said at the top of it. Software writes
// every summary; the line says so and names the record it worked from, so a
// reader knows what kind of account this is before reading it.
function summaryBasis(meeting) {
  if (meeting.isAgendaOnly) return "the posted agenda";
  if (meeting.civicItems && !meeting.duration) return "the agenda and the official vote record";
  return "the meeting’s recording or official minutes";
}

// A jurisdiction's avatar: its logo image or, when it has none or the image
// fails to load, a monogram (a circle in its accent with its initials in the
// label face). `source` is the jurisdiction key; `label` is the accessible
// name, the text the image carries as `alt`. Each call site passes its own
// size and the styles that differ between them (border, opacity, shadow).
const _MONOGRAM_FONT_SIZE = { 1: 68, 2: 60, 3: 48 }; // by character count, in a 100-unit circle
const _LABEL_CAP_HEIGHT   = 0.7;                     // em; Bebas Neue, and near enough for most sans faces

// The source filter chips, one per board. A dozen boards wrap to six rows on a
// phone and push the list below the fold, so with `scroll` the chips sit in one
// row that scrolls sideways: a fade marks each edge that has more, and the
// chosen chip is brought into view. The row is moved by setting scrollLeft,
// never scrollIntoView, which would also scroll the page the tracker is
// embedded in. EDGE is the panel's side padding, which the row bleeds across.
function ChipRow({ scroll, activeKey, style, children }) {
  const EDGE = 14;
  const ref = useRef(null);
  const [more, setMore] = useState({ left: false, right: false });
  const measure = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    const left = el.scrollLeft > 4, right = el.scrollLeft + el.clientWidth < el.scrollWidth - 4;
    setMore(m => (m.left === left && m.right === right ? m : { left, right }));
  }, []);
  useEffect(() => {
    if (!scroll) return undefined;
    measure();
    window.addEventListener("resize", measure);
    return () => window.removeEventListener("resize", measure);
  }, [scroll, measure]);
  useEffect(() => {
    const el = ref.current;
    const chip = scroll && el && el.querySelector('[aria-pressed="true"]');
    if (!chip) return;
    const start = chip.offsetLeft - EDGE, end = chip.offsetLeft + chip.offsetWidth + EDGE;
    if (start < el.scrollLeft) el.scrollLeft = start;
    else if (end > el.scrollLeft + el.clientWidth) el.scrollLeft = end - el.clientWidth;
    measure();
  }, [scroll, activeKey, measure]);

  if (!scroll) return <div style={{ display: "flex", gap: "6px", flexWrap: "wrap", ...style }}>{children}</div>;
  const fade = side => ({
    position: "absolute", top: 0, bottom: 0, [side]: -EDGE, width: "34px", pointerEvents: "none",
    background: `linear-gradient(to ${side}, transparent, ${CREAM})`,
    opacity: more[side] ? 1 : 0, transition: "opacity 0.15s",
  });
  return (
    <div style={{ position: "relative", ...style }}>
      <div ref={ref} className="chip-scroll" onScroll={measure} style={{
        position: "relative", display: "flex", gap: "6px", flexWrap: "nowrap",
        overflowX: "auto", WebkitOverflowScrolling: "touch", scrollbarWidth: "none",
        margin: `0 -${EDGE}px`, padding: `0 ${EDGE}px`,
      }}>{children}</div>
      <div aria-hidden="true" style={fade("left")} />
      <div aria-hidden="true" style={fade("right")} />
    </div>
  );
}

// The board filter for the Recent and Upcoming panels. A value is "all", a
// board's key, or "group:<Name>" for every board of one kind.
//
// On a phone the chips scroll in one row (ChipRow). On a wider screen a few
// boards wrap comfortably, but a dozen take five rows of the narrow list
// panel, so from GROUP_FROM boards up they are grouped by kind of body: one
// chip per kind, and the boards of the chosen kind in a second row. A kind
// with a single board shows that board's own chip.
const GROUP_ORDER = ["County", "Cities", "Villages", "Towns", "Schools"];
const GROUP_FROM  = 9;

function _groupOf(j) {
  if (typeof j.group === "string" && j.group.trim()) return j.group.trim();
  const name = `${j.name || ""} ${j.filter_label || ""}`;
  if (/\bschool/i.test(name))      return "Schools";
  if (/\bcounty\b/i.test(name))    return "County";
  if (/\bcity of\b/i.test(name))   return "Cities";
  if (/\bvillage of\b/i.test(name)) return "Villages";
  if (/\btown of\b/i.test(name))   return "Towns";
  return "Other";
}

function sourceMatches(filter, key) {
  if (filter === "all") return true;
  if (filter.startsWith("group:")) return GROUP_OF[key] === filter.slice(6);
  return filter === key;
}

function SourceFilter({ value, onChange, panel, isMobile, large, style }) {
  const pick = key => { track("Filter", { source: key, panel }); onChange(key); };
  const chip = ({ key, label, color, avatar }, active) => (
    <button
      key={key}
      aria-pressed={active}
      aria-label={`Filter ${panel} meetings by ${label}`}
      onClick={() => pick(key)}
      onMouseEnter={e => { if (!active) { e.currentTarget.style.background = `${color}15`; e.currentTarget.style.borderColor = color; e.currentTarget.style.color = color; }}}
      onMouseLeave={e => { if (!active) { e.currentTarget.style.background = "transparent"; e.currentTarget.style.borderColor = "#d0ccc4"; e.currentTarget.style.color = "#666"; }}}
      style={{
        background:    active ? color : "transparent",
        border:        `1.5px solid ${active ? color : "#d0ccc4"}`,
        color:         active ? "#fff" : "#666",
        fontFamily:    FONT_DISPLAY,
        fontSize:      large ? "13.5px" : "12.5px",
        letterSpacing: "0.12em",
        padding:       large ? "6px 13px" : "5px 12px",
        cursor:        "pointer",
        transition:    "all 0.15s",
        display:       "flex", alignItems: "center", gap: large ? "7px" : "6px",
        whiteSpace:    "nowrap",
      }}
    >
      {avatar && (
        <SourceAvatar
          source={key}
          label={label}
          size={large ? 18 : 16}
          style={{
            flexShrink: 0,
            opacity: active ? 1 : (large ? 0.7 : 0.75),
            border: `${large ? "1.5px" : "1px"} solid ${active ? "rgba(255,255,255,0.5)" : "transparent"}`,
            transition: "opacity 0.15s",
          }}
        />
      )}
      {label}
    </button>
  );
  const board = o => chip({ ...o, avatar: o.key !== "all" }, value === o.key);

  if (isMobile || JURISDICTIONS.length < GROUP_FROM) {
    return <ChipRow scroll={isMobile} activeKey={value} style={style}>{FILTER_OPTIONS.map(board)}</ChipRow>;
  }

  const byKey = Object.fromEntries(FILTER_OPTIONS.map(o => [o.key, o]));
  const openName = value.startsWith("group:") ? value.slice(6) : GROUP_OF[value];
  const open = GROUPS.find(g => g.name === openName && g.keys.length > 1);
  return (
    <div style={style}>
      <ChipRow>
        {board(byKey.all)}
        {GROUPS.map(g => g.keys.length === 1
          ? board(byKey[g.keys[0]])
          : chip({ key: `group:${g.name}`, label: `${g.name} · ${g.keys.length}`, color: INK_RAW, avatar: false },
                 !!open && open.name === g.name))}
      </ChipRow>
      {open && (
        <div role="group" aria-label={`${open.name}: choose one`}>
          <ChipRow style={{ marginTop: "6px", paddingLeft: "8px", borderLeft: `2px solid ${RULE}` }}>
            {open.keys.map(k => board(byKey[k]))}
          </ChipRow>
        </div>
      )}
    </div>
  );
}

function SourceAvatar({ source, label, size, style, ...rest }) {
  const sc = SOURCE_CONFIG[source];
  const [failedSrc, setFailedSrc] = useState(null);
  const circle = { width: size, height: size, borderRadius: "50%" };

  if (sc.avatar && failedSrc !== sc.avatar) {
    return (
      <img
        src={sc.avatar}
        alt={label}
        onError={() => setFailedSrc(sc.avatar)}
        style={{ ...circle, objectFit: "cover", ...style }}
        {...rest}
      />
    );
  }

  // Drawn as SVG so the capitals are centred on the circle by their own height
  // (baseline = centre + half the cap height). Centring an HTML line box
  // instead leaves them about a pixel high at the 16-22px sizes.
  const fontSize = _MONOGRAM_FONT_SIZE[Array.from(sc.monogram).length] || 60;
  return (
    <svg
      role="img"
      aria-label={label}
      viewBox="0 0 100 100"
      style={{
        ...circle,
        background: sc.accent, color: sc.monogramColor,
        fontFamily: FONT_DISPLAY, userSelect: "none",
        ...style,
      }}
      {...rest}
    >
      <text
        aria-hidden="true"
        x="50" y={50 + (_LABEL_CAP_HEIGHT / 2) * fontSize}
        textAnchor="middle" fontSize={fontSize} fill="currentColor"
      >{sc.monogram}</text>
    </svg>
  );
}

function MeetingCard({ meeting, parts, onClick, active }) {
  const cs  = getCommitteeStyle(meeting.committee);
  const src = SOURCE_CONFIG[meeting.source];
  const [hov, setHov] = useState(false);

  const title      = parts ? _partInfo(meeting).base : meeting.title;
  const duration   = parts && parts.every(p => p.duration)
    ? _fmtMinutes(parts.reduce((sum, p) => sum + _minutes(p.duration), 0))
    : meeting.duration;
  const agendaOnly = parts ? parts.every(p => p.isAgendaOnly) : meeting.isAgendaOnly;
  const isNew      = parts ? parts.some(p => p.badge) : meeting.badge;

  return (
    <button
      onClick={() => onClick(meeting)}
      onMouseEnter={() => setHov(true)}
      onMouseLeave={() => setHov(false)}
      style={{
        display: "block", width: "100%", textAlign: "left",
        background: active ? "#fffdf8" : hov ? `${src.accent}12` : "#fff",
        border: "none", cursor: "pointer",
        borderBottom: `1px solid ${RULE}`,
        borderLeft: active ? `4px solid ${src.accent}` : hov ? `4px solid ${src.accent}88` : "4px solid transparent",
        padding: 0, transition: "all 0.18s ease",
        transform: hov && !active ? "translateX(2px)" : "translateX(0)",
      }}
    >

      <div style={{
        background: cs.bg, padding: "4px 14px",
        display: "flex", alignItems: "center", justifyContent: "space-between",
      }}>
        <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>

          <span style={{
            fontFamily: FONT_DISPLAY_NARROW,
            fontSize: "11px", letterSpacing: "0.16em",
            background: "rgba(0,0,0,0.22)", color: "#fff",
            padding: "1px 5px", borderRadius: "1px",
          }}>{src.short}</span>
          <span style={{
            fontFamily: FONT_DISPLAY_NARROW,
            fontSize: "12px", letterSpacing: "0.16em", color: "#fff",
          }}>{meeting.committee.toUpperCase()}</span>
        </div>
        <div style={{ display: "flex", gap: "4px", alignItems: "center" }}>
          {agendaOnly && (
            <span style={{
              background: "rgba(0,0,0,0.2)", color: "#fff",
              fontSize: "11px", fontWeight: 700,
              letterSpacing: "0.1em", padding: "1px 4px", borderRadius: "1px",
              border: "1px solid rgba(255,255,255,0.35)",
            }}>{isClosedSession(meeting) ? "CLOSED SESSION" : "AGENDA ONLY"}</span>
          )}
          {isNew && (
            <span style={{
              background: "#FFE566", color: "#111",
              fontSize: "11px", fontWeight: 900,
              letterSpacing: "0.12em", padding: "1px 5px", borderRadius: "1px",
            }}>NEW</span>
          )}
        </div>
      </div>


      <div style={{ padding: "10px 14px 12px", display: "flex", gap: "11px", alignItems: "flex-start" }}>


        <div style={{
          flexShrink: 0, width: "42px",
          border: `1px solid ${RULE}`,
          borderRadius: "4px",
          overflow: "hidden",
          boxShadow: "0 1px 3px rgba(0,0,0,0.07)",
        }}>
          <div style={{
            background: src.accent,
            padding: "2px 0",
            textAlign: "center",
            fontFamily: FONT_DISPLAY,
            fontSize: "11px", letterSpacing: "0.14em", color: "#fff",
          }}>{meeting.shortDate.split(" ")[0]}</div>
          <div style={{
            background: "#fff",
            padding: "3px 0 4px",
            textAlign: "center",
            fontFamily: FONT_DISPLAY,
            fontSize: "22px", lineHeight: 1, color: INK, letterSpacing: "0.02em",
          }}>{meeting.shortDate.split(" ")[1]}</div>
        </div>

        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ display: "flex", alignItems: "flex-start", gap: "8px", marginBottom: "5px" }}>
            <div style={{
              fontFamily: FONT_HEADLINE,
              fontSize: "15px", fontWeight: 700, color: INK,
              lineHeight: 1.25, flex: 1, minWidth: 0,
            }}>{title}</div>
            <SourceAvatar
              source={meeting.source}
              label={src.label}
              size={22}
              style={{
                flexShrink: 0,
                border: `1.5px solid ${src.accent}`,
                opacity: active || hov ? 1 : 0.75,
                transition: "opacity 0.15s",
              }}
            />
          </div>
          {(duration || parts) && (
            <div style={{ fontFamily: FONT_BODY, fontSize: "12.5px", color: "#666" }}>
              {duration && <><span aria-hidden="true">{"›"}</span> {duration}</>}
              {duration && parts && <span aria-hidden="true">{" · "}</span>}
              {parts && `${parts.length} parts`}
            </div>
          )}
        </div>
      </div>
    </button>
  );
}

// ── Shared sub-components ────────────────────────────────────────────────────

function ColHead({ children, dark, accent }) {
  return (
    <div style={{
      fontFamily: FONT_DISPLAY,
      fontSize: "15px", letterSpacing: "0.2em",
      color: "#fff",
      background: dark ? INK : (accent || TEAL),
      padding: "12px 14px",
      textAlign: "center",
    }}>{children}</div>
  );
}

function DocChips({ docs, accent }) {
  if (!docs || !docs.length) return null;
  const items = docs.map((doc, di) => {
    const docName = typeof doc === "string" ? doc : doc.name;
    const docUrl  = typeof doc === "string" ? null : doc.url;
    const chipStyle = {
      fontFamily: FONT_DISPLAY, fontSize: "11px",
      letterSpacing: "0.1em", padding: "2px 7px",
      background: docUrl ? "#fff" : CREAM,
      color: docUrl ? (accent || TEAL) : "#666",
      border: "1px solid " + (docUrl ? (accent || TEAL) : RULE),
      display: "inline-block",
    };
    const chip = <span style={chipStyle}>{docName}</span>;
    if (docUrl) {
      return <a key={di} href={docUrl} target="_blank" rel="noreferrer" style={{ textDecoration: "none" }}>{chip}</a>;
    }
    return <span key={di}>{chip}</span>;
  });
  return <div style={{ display: "flex", flexWrap: "wrap", gap: "4px", marginTop: "7px" }}>{items}</div>;
}

function VoteChip({ passed }) {
  return (
    <span style={{
      fontFamily: FONT_DISPLAY,
      fontSize: "12px", letterSpacing: "0.12em",
      padding: "2px 8px",
      background: passed ? "#1e5c2a" : "#7B2D2D",
      color: "#fff", flexShrink: 0,
    }}>{passed ? "PASSED" : "FAILED"}</span>
  );
}

function SummaryDetail({ meeting, onBack, isMobile, onTopicClick, onSelectPart }) {
  const [tab, setTab] = useState("summary");
  const cs  = getCommitteeStyle(meeting.committee);
  const src = SOURCE_CONFIG[meeting.source];
  const parts  = PARTS_BY_ID[meeting.id];
  const closed = isClosedSession(meeting);
  // Room the avatar and its ring take in the header's top-right corner, plus
  // a gap. Rows that sit beside the avatar stop this far short of the edge.
  const avatarClear = isMobile ? "64px" : "88px";

  const hasCivic = !!(meeting.civicItems && meeting.civicItems.length);
  // The portal's own vote records (civicItems) name each member and take
  // precedence once the portal has recorded a vote. Until it has, the votes
  // drawn from the recording or minutes are shown instead of an empty list.
  const anyVote = items => (items || []).some(it => (it.votes && it.votes.length) || anyVote(it.children));
  const hasVotes = !(hasCivic && anyVote(meeting.civicItems)) && !!(meeting.votes && meeting.votes.length);
  const showCivicVotes = hasCivic && !hasVotes;

  const voteTab = (hasCivic || hasVotes) ? [{ id: "votes", label: "Votes" }] : [];
  const tabs = [
    { id: "summary",    label: "Summary"    },
    { id: "agenda",     label: "Agenda"     },
    { id: "discussion", label: "Discussion" },
    { id: "actions",    label: "Actions"    },
    ...voteTab,
    { id: "documents",  label: "Documents"  },
  ];

  // The selected tab survives switching meetings (or parts); fall back to
  // Summary when the new meeting doesn't have it, e.g. no Votes tab —
  // otherwise the pane renders blank.
  useEffect(() => {
    if (!tabs.some(t => t.id === tab)) setTab("summary");
  }, [meeting.id]);

  return (
    <div style={{ height: "100%", display: "flex", flexDirection: "column" }}>


      <div style={{ background: "#fff", position: "relative", overflow: "hidden", flexShrink: 0, borderBottom: `1px solid ${RULE}` }}>
        <div style={{ background: src.accent, height: "4px" }} />


        <div aria-hidden="true" style={{
          position: "absolute", right: "-10px", bottom: "-18px",
          fontFamily: FONT_DISPLAY_NARROW,
          fontSize: isMobile ? "68px" : "90px",
          color: "rgba(0,0,0,0.04)", letterSpacing: "0.05em",
          whiteSpace: "nowrap", pointerEvents: "none", userSelect: "none", lineHeight: 1,
        }}>{meeting.committee.toUpperCase()}</div>

        <div style={{ padding: isMobile ? "14px 18px 18px" : "20px 32px 22px", position: "relative" }}>
          {isMobile && (
            <button onClick={onBack} style={{
              background: "none", border: "none", cursor: "pointer",
              color: src.accent, fontFamily: FONT_BODY,
              fontSize: "13.5px", fontWeight: 600, padding: "0 0 12px",
            }}>{"<- All Meetings"}</button>
          )}


          <div style={{ display: "flex", alignItems: "center", gap: "8px", marginBottom: "10px", flexWrap: "wrap", paddingRight: avatarClear }}>
            <span style={{
              background: src.accent,
              fontFamily: FONT_DISPLAY,
              fontSize: "12px", letterSpacing: "0.16em",
              color: "#fff", padding: "3px 8px",
            }}>{src.label.toUpperCase()}</span>
            <span style={{
              background: cs.bg,
              fontFamily: FONT_DISPLAY,
              fontSize: "12px", letterSpacing: "0.16em",
              color: "#fff", padding: "3px 8px",
            }}>{meeting.committee.toUpperCase()}</span>
            <span style={{
              fontFamily: FONT_DISPLAY,
              fontSize: "12px", letterSpacing: "0.12em", color: "#5a5a5a",
            }}>{meeting.date.toUpperCase()}</span>
            {meeting.duration && (
              <span style={{ fontFamily: FONT_BODY, fontSize: "12.5px", color: "#666" }}>
                <span aria-hidden="true">{"›"}</span> {meeting.duration}
              </span>
            )}
            {meeting.badge && (
              <span style={{
                background: "#FFE566", color: "#111",
                fontSize: "11px", fontWeight: 900, letterSpacing: "0.12em", padding: "2px 6px",
              }}>NEW</span>
            )}
            {meeting.isAgendaOnly && (
              <span style={{
                background: "#F5E6C8", color: "#8B6914",
                fontSize: "11px", fontWeight: 700, letterSpacing: "0.1em", padding: "2px 6px",
                borderRadius: "1px",
              }}>{closed ? "CLOSED SESSION" : "AGENDA ONLY"}</span>
            )}
          </div>

          {parts && (
            <div role="group" aria-label="Meeting parts" style={{ display: "flex", gap: "6px", marginBottom: "10px", flexWrap: "wrap", marginRight: isMobile ? 0 : avatarClear }}>
              {parts.map(p => {
                const on = p.id === meeting.id;
                return (
                  <button key={p.id} aria-pressed={on} onClick={() => { if (!on) onSelectPart(p); }}
                    style={{
                      fontFamily: FONT_DISPLAY, fontSize: "12.5px", letterSpacing: "0.14em",
                      padding: "4px 10px", cursor: on ? "default" : "pointer",
                      border: `1px solid ${on ? src.accent : RULE}`,
                      background: on ? src.accent : "#fff", color: on ? "#fff" : "#5a5a5a",
                    }}>
                    PART {_partInfo(p).part}{p.duration ? ` · ${p.duration.toUpperCase()}` : ""}
                  </button>
                );
              })}
            </div>
          )}

          {meeting.isAgendaOnly && (
            <div style={{
              background: "#FFF8E7", borderLeft: "3px solid #D4A017",
              padding: "8px 12px", marginBottom: "10px",
              // On wide layouts this note sits beside the avatar; on compact
              // ones the badge row above pushes it below.
              marginRight: isMobile ? 0 : avatarClear,
              fontFamily: "'Source Sans 3', 'Source Sans Pro', sans-serif",
              fontSize: "13.5px", color: "#6B5A1E", lineHeight: 1.4,
            }}>
              {closed
                ? <>This was a closed session, which isn&rsquo;t open to the public or recorded.
                    The summary reflects the published agenda: the topics the board was scheduled to take up.</>
                : <>This summary is based on the published agenda, not a recording of the meeting.
                    It shows what was scheduled to be discussed, not necessarily what occurred or how votes were cast.</>}
            </div>
          )}

          <a
            href={src.channel}
            target="_blank"
            rel="noreferrer"
            title={`${src.label} on YouTube`}
            style={{
              position: "absolute",
              top: isMobile ? "12px" : "16px",
              right: isMobile ? "14px" : "24px",
              lineHeight: 0, display: "block", zIndex: 2,
              textDecoration: "none", // a monogram is text; no link underline through it
            }}
          >
            <SourceAvatar
              source={meeting.source}
              label={src.label}
              size={isMobile ? 56 : 80}
              style={{
                border: `2px solid ${src.accent}`,
                display: "block",
                boxShadow: `0 0 0 3px #fff, 0 0 0 5px ${src.accent}`,
                transition: "transform 0.15s, box-shadow 0.15s",
              }}
              onMouseEnter={e => { e.currentTarget.style.transform="scale(1.08)"; e.currentTarget.style.boxShadow=`0 0 0 3px #fff, 0 0 0 6px ${src.accent}`; }}
              onMouseLeave={e => { e.currentTarget.style.transform="scale(1)";    e.currentTarget.style.boxShadow=`0 0 0 3px #fff, 0 0 0 5px ${src.accent}`; }}
            />
          </a>

          <h2 style={{
            fontFamily: FONT_HEADLINE,
            fontSize: isMobile ? "19px" : "24px",
            fontWeight: 700, color: INK,
            margin: "0 0 14px",
            lineHeight: 1.2,
            paddingRight: isMobile ? "56px" : "80px", // keep text clear of avatar
          }}>{meeting.title}</h2>

          {(() => {
            const isYoutube = meeting.url && (meeting.url.includes("youtube.com") || meeting.url.includes("youtu.be"));
            const sameDoc   = meeting.docUrl && meeting.docUrl === meeting.url;
            const primaryLabel = isYoutube
              ? "WATCH ON YOUTUBE"
              : (sameDoc || !meeting.docUrl) ? "VIEW AGENDA & PACKET" : "VIEW MEETING";
            const showSecondary = meeting.docUrl && !sameDoc;
            return (
              <div style={{ display: "flex", gap: "10px", flexWrap: "wrap" }}>
                <a href={meeting.url} target="_blank" rel="noreferrer"
                  onClick={() => track("Outbound Link", { source: meeting.source, kind: primaryLabel })}
                  style={{
                  display: "inline-flex", alignItems: "center", gap: "5px",
                  background: src.accent, color: "#fff",
                  fontFamily: FONT_DISPLAY, fontSize: "12.5px", letterSpacing: "0.14em",
                  padding: "7px 14px", textDecoration: "none", transition: "opacity 0.15s",
                }}
                onMouseEnter={e => e.currentTarget.style.opacity="0.8"}
                onMouseLeave={e => e.currentTarget.style.opacity="1"}
                >{primaryLabel}</a>
                {showSecondary && (
                  <a href={meeting.docUrl} target="_blank" rel="noreferrer" style={{
                    display: "inline-flex", alignItems: "center", gap: "5px",
                    border: `1px solid ${RULE}`, color: "#666",
                    background: "#f5f3ef",
                    fontFamily: FONT_DISPLAY, fontSize: "12.5px", letterSpacing: "0.14em",
                    padding: "7px 14px", textDecoration: "none", transition: "all 0.15s",
                  }}
                  onMouseEnter={e => { e.currentTarget.style.borderColor="#999"; e.currentTarget.style.color=INK; e.currentTarget.style.background="#eee"; }}
                  onMouseLeave={e => { e.currentTarget.style.borderColor=RULE; e.currentTarget.style.color="#666"; e.currentTarget.style.background="#f5f3ef"; }}
                  >AGENDA & PACKET</a>
                )}
              </div>
            );
          })()}

          {(meeting.topics || []).length > 0 && (
            <div style={{ display: "flex", flexWrap: "wrap", gap: "6px", marginTop: "12px" }}>
              {meeting.topics.map(t => (
                <button
                  key={t}
                  onClick={() => { track("Filter", { source: "topic", panel: "detail" }); onTopicClick && onTopicClick(t); }}
                  title={`See all meetings about ${t}`}
                  aria-label={`See all meetings about ${t}`}
                  style={{
                    fontFamily: FONT_DISPLAY, fontSize: "12px",
                    letterSpacing: "0.12em", cursor: "pointer",
                    color: src.accent, background: "transparent",
                    border: `1px solid ${src.accent}55`, borderRadius: "999px",
                    padding: "3px 10px", lineHeight: 1.4, transition: "all 0.15s",
                  }}
                  onMouseEnter={e => { e.currentTarget.style.background = `${src.accent}14`; e.currentTarget.style.borderColor = src.accent; }}
                  onMouseLeave={e => { e.currentTarget.style.background = "transparent"; e.currentTarget.style.borderColor = `${src.accent}55`; }}
                >{t.toUpperCase()}</button>
              ))}
            </div>
          )}
        </div>
      </div>


      <div role="tablist" aria-label="Meeting sections" style={{
        display: "flex", background: CREAM, borderBottom: `2px solid ${RULE}`,
        overflowX: "auto", WebkitOverflowScrolling: "touch", scrollbarWidth: "none", flexShrink: 0,
        padding: "10px 12px 0", gap: isMobile ? "3px" : "4px",
      }}>
        {tabs.map(t => {
          const active = tab === t.id;
          return (
            <button
              key={t.id}
              role="tab"
              aria-selected={active}
              onClick={() => setTab(t.id)}
              onMouseEnter={e => {
                if (!active) {
                  e.currentTarget.style.background = "#fff";
                  e.currentTarget.style.color = src.accent;
                  e.currentTarget.style.borderColor = src.accent;
                }
              }}
              onMouseLeave={e => {
                if (!active) {
                  e.currentTarget.style.background = "transparent";
                  e.currentTarget.style.color = "#666";
                  e.currentTarget.style.borderColor = RULE;
                }
              }}
              style={{
                cursor: "pointer",
                fontFamily: FONT_DISPLAY,
                // Six tabs have to fit a phone's width: tighter there.
                fontSize: isMobile ? "12px" : "12.5px",
                letterSpacing: isMobile ? "0.07em" : "0.14em",
                padding: isMobile ? "7px 7px" : "8px 16px",
                whiteSpace: "nowrap",
                transition: "all 0.15s",
                background:   active ? src.accent : "transparent",
                color:        active ? "#fff" : "#666",
                border:       `1px solid ${active ? src.accent : RULE}`,
                borderBottom: active ? `1px solid ${src.accent}` : `1px solid ${RULE}`,
                marginBottom: active ? "-2px" : "0",
                position: "relative",
              }}
            >{t.label.toUpperCase()}</button>
          );
        })}
      </div>


      <div style={{
        flex: 1, overflowY: "auto", WebkitOverflowScrolling: "touch",
        background: CREAM, padding: isMobile ? "20px 18px 40px" : "26px 32px 40px",
      }}>

        {tab === "summary" && <>
          <div style={{ borderLeft: `4px solid ${src.accent}`, paddingLeft: "20px", marginBottom: "26px" }}>
            <h3 style={{ margin: "0 0 8px", fontWeight: 400, fontFamily: FONT_DISPLAY, fontSize: "12px", letterSpacing: "0.18em", color: src.accent }}>MEETING OVERVIEW</h3>
            <p style={{ fontFamily: FONT_BODY, fontSize: "13.5px", lineHeight: 1.5, color: "#5a5a5a", margin: "0 0 10px" }}>
              Written from {summaryBasis(meeting)}. It is not the official record.
              {meeting.draftMinutes && " The minutes were a draft the board had not yet accepted."}
              {meeting.scanned && " The document was posted as a scanned image and read by software, so check figures and names against the original."}
            </p>
            <p style={{ fontFamily: FONT_BODY, fontSize: "16.5px", lineHeight: 1.8, color: INK, margin: 0, fontStyle: "italic" }}>{meeting.overview}</p>
              {meeting.isAgendaOnly && !closed && (
                <div style={{
                  background: "#fffbea", border: "1px solid #e8d87a",
                  padding: "8px 14px", marginTop: "16px",
                  fontFamily: "'Source Sans 3', sans-serif", fontSize: "13.5px",
                  color: "#7a6a00", letterSpacing: "0.03em",
                }}>
                  <strong>AGENDA PREVIEW ONLY</strong> - This summary reflects the published agenda. Actual votes, decisions, and discussion outcomes may differ. {src.portalFirst ? "Where the portal records the votes, this summary is updated once they're posted." : "A full summary will replace it once the meeting’s recording or official minutes are available."}
                </div>
              )}
          </div>
          <div style={{ borderTop: `1px solid ${RULE}`, paddingTop: "22px" }}>
            <h3 style={labelStyle}>Public Comment</h3>
            <p style={bodyStyle}>{meeting.publicComment}</p>
          </div>
        </>}

        {tab === "agenda" && (() => {
          const vid = meeting.url.match(/(?:youtu\.be\/|v=)([A-Za-z0-9_-]{11})/)?.[1];
          const toSec = t => { const p = t.split(":").map(Number); return p.length === 3 ? p[0]*3600+p[1]*60+p[2] : p[0]*60+p[1]; };
          // Determine if ANY agenda item has a real timestamp
          const anyHasTimestamp = vid && meeting.agenda.some(e => e.time && e.time !== "N/A" && /^\d/.test(e.time));
          return (
            <>
              <h3 style={labelStyle}>Agenda Items</h3>
              <div style={{ marginTop: "4px" }}>
                {meeting.agenda.map((entry, i) => {
                  const hasTimestamp = anyHasTimestamp && entry.time && entry.time !== "N/A" && /^\d/.test(entry.time);
                  const ytUrl = hasTimestamp ? `https://www.youtube.com/watch?v=${vid}&t=${toSec(entry.time)}s` : null;
                  return (
                    <div key={i} style={{ display: "flex", alignItems: "flex-start", gap: "14px", padding: "11px 0", borderBottom: `1px solid ${RULE}` }}>
                      {anyHasTimestamp && (
                        hasTimestamp ? (
                          <a href={ytUrl} target="_blank" rel="noreferrer" title={`Watch at ${entry.time}`}
                            style={{
                              fontFamily: FONT_DATA, fontSize: "12.5px", fontWeight: 700,
                              color: src.accent, minWidth: "50px", textAlign: "right",
                              flexShrink: 0, textDecoration: "none",
                              borderBottom: `1px dashed ${src.accent}`,
                              lineHeight: 1, paddingTop: "3px", transition: "opacity 0.15s",
                            }}
                            onMouseEnter={e => e.currentTarget.style.opacity="0.6"}
                            onMouseLeave={e => e.currentTarget.style.opacity="1"}
                          >{entry.time}</a>
                        ) : (
                          <span style={{
                            fontFamily: FONT_DATA, fontSize: "12.5px",
                            color: "#666", minWidth: "50px", textAlign: "right",
                            flexShrink: 0, lineHeight: 1, paddingTop: "3px",
                          }}>--:--</span>
                        )
                      )}
                      <div style={{ width: "6px", height: "6px", minWidth: "6px", borderRadius: "50%", background: src.accent, marginTop: "5px", flexShrink: 0 }} />
                      <span style={bodyStyle}>{entry.item}</span>
                    </div>
                  );
                })}
              </div>
            </>
          );
        })()}

        {tab === "discussion" && meeting.discussions.map((d, i) => (
          <div key={i} style={{
            padding: "16px 18px", marginBottom: "0",
            background: i % 2 === 0 ? "#fff" : CREAM,
            borderBottom: `1px solid ${RULE}`,
            cursor: "default", transition: "background 0.15s",
          }}
          onMouseEnter={e => e.currentTarget.style.background = `${src.accent}18`}
          onMouseLeave={e => e.currentTarget.style.background = i % 2 === 0 ? "#fff" : CREAM}
          >
            <div style={{ fontFamily: FONT_HEADLINE, fontSize: "16.5px", fontWeight: 700, color: INK, margin: "0 0 10px", paddingBottom: "7px", borderBottom: `2px solid ${RULE}` }}>{d.item}</div>
            <p style={bodyStyle}>{d.body}</p>
          </div>
        ))}

        {tab === "actions" && (() => {
          const topics = meeting.civicItems
            ? meeting.civicItems
                .filter(it => it.number !== "1" && !it.name.toLowerCase().startsWith("adjournment"))
                .flatMap(it => it.children && it.children.length ? it.children : [it])
                .filter(it => !it.name.toLowerCase().includes("minutes of the preceding") && !it.name.toLowerCase().startsWith("adjournment"))
            : meeting.discussions.map((d, i) => ({ number: String(i + 1), name: d.item, docs: [] }));

          const actions = meeting.actionItems;

          return (
            <div style={{ border: `1px solid ${RULE}`, overflow: "hidden" }}>


              <div style={{ display: "grid", gridTemplateColumns: isMobile ? "1fr" : "1fr 1fr" }}>
                <ColHead accent={src.accent}>Topics Discussed</ColHead>
                <div style={{ borderLeft: isMobile ? "none" : `1px solid #333`, borderTop: isMobile ? `1px solid #333` : "none" }}>
                  <ColHead dark accent={src.accent}>{"Actions & Next Steps"}</ColHead>
                </div>
              </div>


              <div style={{ display: "grid", gridTemplateColumns: isMobile ? "1fr" : "1fr 1fr", borderTop: `1px solid ${RULE}` }}>


                <div style={{ borderRight: isMobile ? "none" : `1px solid ${RULE}`, borderBottom: isMobile ? `1px solid ${RULE}` : "none" }}>
                  {topics.map((topic, i) => (
                    <div
                      key={i}
                      style={{
                        padding: "12px 14px",
                        borderBottom: i < topics.length - 1 ? `1px solid ${RULE}` : "none",
                        background: i % 2 === 0 ? "#fff" : CREAM,
                        cursor: "default",
                        transition: "background 0.15s",
                      }}
                      onMouseEnter={e => e.currentTarget.style.background = `${src.accent}18`}
                      onMouseLeave={e => e.currentTarget.style.background = i % 2 === 0 ? "#fff" : CREAM}
                    >
                      <div style={{ display: "flex", gap: "8px", alignItems: "flex-start" }}>
                        <span style={{
                          fontFamily: FONT_DISPLAY,
                          fontSize: "12px", letterSpacing: "0.08em",
                          color: src.accent, flexShrink: 0,
                          paddingTop: "2px", minWidth: "20px",
                        }}>{topic.number}</span>
                        <span style={{
                          fontFamily: FONT_BODY,
                          fontSize: "15px", lineHeight: 1.6, color: INK,
                        }}>{topic.name}</span>
                      </div>
                      <DocChips docs={topic.docs} accent={src.accent} />
                    </div>
                  ))}
                </div>


                <div>
                  {actions.map((action, i) => (
                    <div
                      key={i}
                      style={{
                        padding: "12px 14px",
                        borderBottom: i < actions.length - 1 ? `1px solid ${RULE}` : "none",
                        background: i % 2 === 0 ? "#fff" : CREAM,
                        cursor: "default",
                        transition: "background 0.15s",
                      }}
                      onMouseEnter={e => e.currentTarget.style.background = `${src.accent}18`}
                      onMouseLeave={e => e.currentTarget.style.background = i % 2 === 0 ? "#fff" : CREAM}
                    >
                      <div style={{ display: "flex", gap: "8px", alignItems: "flex-start" }}>
                        <span style={{
                          display: "inline-flex", alignItems: "center", justifyContent: "center",
                          width: "18px", height: "18px", minWidth: "18px",
                          background: src.accent, color: "#fff", borderRadius: "50%",
                          fontFamily: FONT_DISPLAY, fontSize: "12px",
                          marginTop: "2px", flexShrink: 0,
                        }}>{i + 1}</span>
                        <span style={{
                          fontFamily: FONT_BODY,
                          fontSize: "15px", lineHeight: 1.6, color: INK,
                        }}>{action}</span>
                      </div>
                    </div>
                  ))}
                  {actions.length === 0 && (
                    <div style={{ padding: "16px 14px", fontFamily: FONT_BODY, fontSize: "15px", color: "#666", fontStyle: "italic" }}>
                      No formal actions recorded.
                    </div>
                  )}
                </div>

              </div>
            </div>
          );
        })()}

        {tab === "votes" && showCivicVotes && (() => {
          const VoteBar = ({ votes, label, color }) => {
            if (!votes.length) return null;
            return (
              <div style={{ flex: 1 }}>
                <div style={{
                  background: color, padding: "5px 10px", marginBottom: "6px",
                  fontFamily: FONT_DISPLAY,
                  fontSize: "12.5px", letterSpacing: "0.12em", color: "#fff",
                  textAlign: "center",
                }}>{label}</div>
                <div style={{
                  fontFamily: FONT_BODY,
                  fontSize: "28px", fontWeight: 700, textAlign: "center",
                  color: INK, lineHeight: 1,
                }}>{votes.length}</div>
                <div style={{
                  fontFamily: FONT_BODY,
                  fontSize: "12px", color: "#666", marginTop: "8px", lineHeight: 1.6,
                  textAlign: "center",
                }}>
                  {votes.map((n, i) => <div key={i}>{n.trim()}</div>)}
                </div>
              </div>
            );
          };

          const isPublicCommentItem = (item) =>
            item.name.toLowerCase().startsWith("public comment");

          const renderItem = (item, depth = 0, index = 0) => {
            const hasVotes    = item.votes && item.votes.length > 0;
            const hasDocs     = item.docs  && item.docs.length  > 0;
            const hasChildren = item.children && item.children.length > 0;
            const isPublicComment = isPublicCommentItem(item);
            const isEmpty = !hasVotes && !hasDocs && !hasChildren && !isPublicComment;

            return (
              <div key={`${depth}-${index}`} style={{ marginBottom: depth === 0 ? "20px" : "14px" }}>

                <div style={{
                  display: "flex", alignItems: "flex-start", gap: "10px",
                  padding: depth === 0 ? "10px 0 8px" : "6px 0 4px",
                  borderTop: depth === 0 ? `2px solid ${RULE}` : "none",
                }}>
                  <span style={{
                    fontFamily: FONT_DISPLAY,
                    fontSize: "13.5px", letterSpacing: "0.1em",
                    color: depth === 0 ? src.accent : "#666",
                    flexShrink: 0, minWidth: "24px",
                    paddingTop: "1px",
                  }}>{item.number || (depth > 0 ? "•" : "")}</span>
                  <div style={{ flex: 1 }}>
                    <span style={{
                      fontFamily: depth === 0 ? FONT_HEADLINE : FONT_BODY,
                      fontSize: depth === 0 ? "16px" : "15px",
                      fontWeight: depth === 0 ? 700 : (isEmpty ? 400 : 600),
                      color: isEmpty ? "#666" : INK,
                      fontStyle: "normal",
                      lineHeight: 1.4,
                    }}>{item.name ? item.name.replace(/<[^>]*>/g, "") : ""}</span>
                  </div>
                </div>


                {isPublicComment && meeting.publicComment && (
                  <div style={{
                    marginLeft: "28px", marginBottom: "10px",
                    padding: "12px 16px",
                    background: "#fff",
                    border: `1px solid ${RULE}`,
                    borderLeft: `4px solid ${src.accent}`,
                  }}>
                    <div style={{
                      fontFamily: FONT_DISPLAY,
                      fontSize: "11px", letterSpacing: "0.16em",
                      color: src.accent, marginBottom: "7px",
                    }}>PUBLIC COMMENT</div>
                    <p style={{
                      fontFamily: FONT_BODY,
                      fontSize: "15px", lineHeight: 1.75,
                      color: INK, margin: 0,
                    }}>{meeting.publicComment}</p>
                  </div>
                )}


                {item.votes.map((v, vi) => (
                  <div key={vi} style={{
                    marginLeft: depth === 0 ? "0" : "28px",
                    marginBottom: "12px",
                    background: "#fff",
                    border: `1px solid ${RULE}`,
                    borderLeft: `4px solid ${v.passed ? "#1e5c2a" : "#7B2D2D"}`,
                  }}>

                    <div style={{
                      padding: "10px 14px 8px",
                      borderBottom: `1px solid ${RULE}`,
                      display: "flex", alignItems: "center", gap: "10px", flexWrap: "wrap",
                    }}>
                      <VoteChip passed={v.passed} />
                      <span style={{
                        fontFamily: FONT_BODY,
                        fontSize: "15px", fontWeight: 600, color: INK,
                        fontStyle: "italic", flex: 1,
                      }}>Motion: {v.motion}</span>
                    </div>

                    <div style={{
                      padding: "7px 14px 8px",
                      borderBottom: `1px solid ${RULE}`,
                      fontFamily: FONT_BODY,
                      fontSize: "13.5px", color: "#666",
                    }}>
                      Initiated by <strong style={{color: INK}}>{v.initiator}</strong>
                      {v.seconder && <>, seconded by <strong style={{color: INK}}>{v.seconder}</strong></>}
                    </div>

                    <div style={{ display: "flex", gap: "1px", padding: "12px 14px" }}>
                      <VoteBar votes={v.yes}     label="Yes"     color="#2D5A3D" />
                      {(v.no.length > 0 || v.yes.length > 0) && (
                        <VoteBar votes={v.no.length ? v.no : []} label="No" color="#7B2D2D" />
                      )}
                      {v.abstain && v.abstain.length > 0 && (
                        <VoteBar votes={v.abstain} label="Abstain" color="#8a7a2a" />
                      )}
                      {v.no.length === 0 && (
                        <div style={{ flex: 1, textAlign: "center" }}>
                          <div style={{ background: "#7B2D2D", padding: "5px 10px", marginBottom: "6px", fontFamily: FONT_DISPLAY, fontSize: "12.5px", letterSpacing: "0.12em", color: "#fff" }}>No</div>
                          <div style={{ fontFamily: FONT_BODY, fontSize: "28px", fontWeight: 700, color: "#666" }}>0</div>
                        </div>
                      )}
                    </div>
                  </div>
                ))}


                {hasDocs && (
                  <div style={{
                    marginLeft: depth === 0 ? "0" : "28px",
                    marginBottom: "8px",
                    display: "flex", flexWrap: "wrap", gap: "6px",
                  }}>
                    {item.docs.map((doc, di) => {
                      const docName = typeof doc === "string" ? doc : doc.name;
                      const docUrl  = typeof doc === "string" ? null : doc.url;
                      const chip = (
                        <span style={{
                          fontFamily: FONT_DISPLAY,
                          fontSize: "11px", letterSpacing: "0.1em",
                          background: docUrl ? "#fff" : CREAM,
                          color: docUrl ? src.accent : "#666",
                          border: `1px solid ${docUrl ? src.accent : RULE}`,
                          padding: "3px 8px",
                          display: "inline-flex", alignItems: "center", gap: "4px",
                          transition: "all 0.15s",
                        }}>
                           {docName}
                        </span>
                      );
                      return docUrl ? (
                        <a key={di} href={docUrl} target="_blank" rel="noreferrer"
                          onClick={() => track("Outbound Link", { source: meeting.source, kind: "AGENDA DOCUMENT" })}
                          style={{ textDecoration: "none" }}
                          onMouseEnter={e => e.currentTarget.querySelector("span").style.background = "#fef0ee"}
                          onMouseLeave={e => e.currentTarget.querySelector("span").style.background = "#fff"}
                        >{chip}</a>
                      ) : (
                        <span key={di}>{chip}</span>
                      );
                    })}
                  </div>
                )}


                {hasChildren && (
                  <div style={{ marginLeft: depth === 0 ? "14px" : "28px" }}>
                    {item.children.map((child, ci) => renderItem(child, depth + 1, ci))}
                  </div>
                )}
              </div>
            );
          };

          return (
            <>
              <div style={{ ...labelStyle, marginBottom: "16px" }}>
                Motions & Votes - Sourced from{" "}
                <a href={`https://${src.docHost}`} target="_blank" rel="noreferrer"
                  style={{ color: src.accent, textDecoration: "none", fontWeight: 600 }}>
                  CivicClerk
                </a>
              </div>
              {meeting.civicItems.map((item, ii) => renderItem(item, 0, ii))}
            </>
          );
        })()}

        {tab === "votes" && hasVotes && (
          <>
            <h3 style={{ ...labelStyle, marginBottom: "4px" }}>Motions & Votes</h3>
            <p style={{ ...bodyStyle, color: "#5a5a5a", marginBottom: "16px", fontSize: "13.5px" }}>
              Extracted from the meeting {meeting.isAgendaOnly ? "record" : "recording or official minutes"} — see the source documents for the authoritative record.
            </p>
            {meeting.votes.map((v, vi) => (
              <div key={vi} style={{
                background: "#fff", border: `1px solid ${RULE}`,
                borderLeft: `4px solid ${
                  /fail|denied|reject/i.test(v.outcome || "") ? "#7B2D2D"
                  : /tabl|postpon|refer/i.test(v.outcome || "") ? "#8B6914"
                  : "#2D5A3D"}`,
                padding: "12px 16px", marginBottom: "10px",
              }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", gap: "10px", flexWrap: "wrap" }}>
                  <div style={{ fontFamily: FONT_HEADLINE, fontWeight: 700, fontSize: "16px", color: INK, flex: 1, minWidth: "200px" }}>
                    {v.item}
                  </div>
                  <div style={{ fontFamily: FONT_DISPLAY, fontSize: "13.5px", letterSpacing: "0.1em", whiteSpace: "nowrap",
                    color: /fail|denied|reject/i.test(v.outcome || "") ? "#7B2D2D"
                         : /tabl|postpon|refer/i.test(v.outcome || "") ? "#8B6914"
                         : "#2D5A3D" }}>
                    {(v.outcome || "").toUpperCase()}{v.tally ? ` · ${v.tally}` : ""}
                  </div>
                </div>
                {v.motion && (
                  <div style={{ ...bodyStyle, fontSize: "14px", marginTop: "6px", color: "#444" }}>{v.motion}</div>
                )}
                {(v.mover || v.second) && (
                  <div style={{ fontFamily: FONT_BODY, fontSize: "12.5px", color: "#666", marginTop: "6px", fontStyle: "italic" }}>
                    {v.mover ? `Moved by ${v.mover}` : ""}{v.mover && v.second ? " · " : ""}{v.second ? `Seconded by ${v.second}` : ""}
                  </div>
                )}
                {/* Who voted no or abstained: only where the record names them. */}
                {[["Voted no", v.no], ["Abstained", v.abstain]].map(([label, names]) =>
                  Array.isArray(names) && names.length > 0 && (
                    <div key={label} style={{ fontFamily: FONT_BODY, fontSize: "14px", color: "#444", marginTop: "6px" }}>
                      <span style={{ fontFamily: FONT_DISPLAY, fontSize: "12.5px", letterSpacing: "0.1em", color: "#5a5a5a" }}>
                        {label.toUpperCase()}:
                      </span>{" "}
                      {names.join(", ")}
                    </div>
                  ))}
              </div>
            ))}
          </>
        )}

                {tab === "documents" && <>
          <h3 style={labelStyle}>Official Documents</h3>
          <p style={{ ...bodyStyle, color: "#5a5a5a", marginBottom: "18px", marginTop: "4px" }}>
            Published by {SOURCE_CONFIG[meeting.source].label} and linked from the meeting's YouTube description.
          </p>
          {meeting.docUrl ? (
            <a href={meeting.docUrl} target="_blank" rel="noreferrer" style={{ textDecoration: "none" }}>
              <div style={{
                display: "flex", alignItems: "center", gap: "16px",
                padding: "16px 18px", background: "#fff",
                border: `1px solid ${RULE}`, borderLeft: `4px solid ${src.accent}`,
                transition: "box-shadow 0.15s",
              }}
              onMouseEnter={e => e.currentTarget.style.boxShadow="0 2px 12px rgba(0,0,0,0.08)"}
              onMouseLeave={e => e.currentTarget.style.boxShadow="none"}
              >
                <span style={{ fontSize: "26px", lineHeight: 1 }}></span>
                <div>
                  <div style={{ fontFamily: FONT_HEADLINE, fontSize: "16px", fontWeight: 700, color: INK, marginBottom: "3px" }}>{"Meeting Agenda & Packet"}</div>
                  <div style={{ fontFamily: FONT_DISPLAY, fontSize: "12px", letterSpacing: "0.12em", color: src.accent }}>
                    {SOURCE_CONFIG[meeting.source].docHost.toUpperCase()} <span aria-hidden="true">{"→ VIEW PDF →"}</span>
                  </div>
                </div>
              </div>
            </a>
          ) : (
            <p style={{ ...bodyStyle, color: "#5a5a5a", fontStyle: "italic" }}>No documents linked for this meeting.</p>
          )}
        </>}

        {INSTANCE.corrections_email && (
          <div style={{ borderTop: `1px solid ${RULE}`, marginTop: "30px", paddingTop: "14px", fontFamily: FONT_BODY, fontSize: "13.5px", color: "#5a5a5a", lineHeight: 1.6 }}>
            See something wrong in this summary?{" "}
            <a href={correctionMailto(meeting)}
              onClick={() => track("Correction Link", { source: meeting.source })}
              style={{ color: src.accent, fontWeight: 600 }}>Request a correction</a>
            . An editor reviews every request, and fixes are logged.
          </div>
        )}
      </div>
    </div>
  );
}

const labelStyle = { margin: 0, fontWeight: 400, fontFamily: FONT_DISPLAY, fontSize: "12px", letterSpacing: "0.18em", color: "#5a5a5a", marginBottom: "12px", paddingBottom: "5px", borderBottom: `1px solid ${RULE}` };
const bodyStyle  = { fontFamily: FONT_BODY, fontSize: "16px", lineHeight: 1.8, color: "#2A2015", margin: 0 };

// ─── Agenda previews (Upcoming panel) ────────────────────────────────────────
// The engine attaches an optional `preview` to an upcoming record once its
// agenda is posted (engine/previews.py). Vote and hearing tags are filled,
// discussion and report tags outlined — the difference is fill and the word
// itself, never hue. Text colours here are ink and fixed dark greys rather
// than the jurisdiction accent, which doesn't reliably clear AA on the page
// background (the accent is only the decorative left rule).
const _PREVIEW_ACTIONS = {
  vote:       { label: "VOTE",       strong: true  },
  hearing:    { label: "HEARING",    strong: true  },
  discussion: { label: "DISCUSSION", strong: false },
  report:     { label: "REPORT",     strong: false },
};

// Whole days from today to the meeting date (both "YYYY-MM-DD"); 0 for today.
function _daysBefore(dateStr, todayStr) {
  const ms = Date.parse(dateStr + "T00:00:00Z") - Date.parse(todayStr + "T00:00:00Z");
  return Number.isFinite(ms) ? Math.max(0, Math.round(ms / 86400000)) : 0;
}

// Minutes past midnight for "9:00 AM" / "1:30 PM", so a day's meetings sort by
// the clock (as text, "9:00 AM" lands after "3:00 PM"). No time sorts first.
function _clock(time) {
  const m = /^(\d{1,2}):(\d{2})\s*([AP])M$/i.exec((time || "").trim());
  if (!m) return -1;
  return (Number(m[1]) % 12 + (m[3].toUpperCase() === "P" ? 12 : 0)) * 60 + Number(m[2]);
}

// "November 17" in the instance timezone, or "" for a missing/unparseable stamp.
function _previewDraftedOn(iso) {
  const d = new Date(iso);
  if (!iso || isNaN(d)) return "";
  return d.toLocaleDateString("en-US", {
    timeZone: INSTANCE.timezone || "UTC", month: "long", day: "numeric",
  });
}

// A meeting's stable identity across filter changes (list indexes shift).
function _previewKey(ev) {
  return [ev.source, ev.date, ev.time, ev.name].join("|");
}

function AgendaPreview({ preview, url, accent, open, onToggle, panelId, describedBy }) {
  const items     = Array.isArray(preview.items) ? preview.items : [];
  const draftedOn = _previewDraftedOn(preview.generated);
  return (
    <div style={{ borderBottom: `1px solid ${RULE}`, background: "#fff" }}>
      <button
        type="button"
        data-agenda-preview="toggle"
        aria-expanded={open}
        aria-controls={panelId}
        aria-describedby={describedBy}
        onClick={onToggle}
        onMouseEnter={e => { e.currentTarget.style.background = `${accent}12`; }}
        onMouseLeave={e => { e.currentTarget.style.background = open ? `${accent}12` : "transparent"; }}
        style={{
          width: "100%", minHeight: "40px",
          // 52px = row padding + avatar + gap, so the label sits under the name.
          padding: "0 14px 0 52px",
          // Tinted while open (as the row is while its calendar menu is open),
          // so the state doesn't hang on a hover that touch screens never clear.
          background: open ? `${accent}12` : "transparent",
          border: "none", cursor: "pointer",
          display: "flex", alignItems: "center", gap: "7px",
          fontFamily: FONT_DISPLAY,
          fontSize: "12.5px", letterSpacing: "0.14em",
          color: INK, textAlign: "left",
          outlineOffset: "-2px",   // full-width: keep the focus ring inside the scroller
          transition: "background 0.12s",
        }}
      >
        {"WHAT'S ON THE AGENDA"}
        <svg aria-hidden="true" width="10" height="10" viewBox="0 0 10 10"
          style={{ flexShrink: 0, transform: open ? "rotate(180deg)" : "none", transition: "transform 0.15s" }}>
          <path d="M1.5 3.25 5 6.75 8.5 3.25" fill="none" stroke="currentColor" strokeWidth="1.6" />
        </svg>
      </button>

      {/* Always in the DOM so aria-controls resolves; `hidden` does the hiding,
          so this element must not set `display`. */}
      <div id={panelId} hidden={!open} style={{
        background: CREAM,
        borderTop: `1px solid ${RULE}`,
        borderLeft: `3px solid ${accent}`,
        padding: "12px 14px 14px",
        overflowWrap: "anywhere",
      }}>
        <p style={{ fontFamily: FONT_BODY, fontSize: "16px", lineHeight: 1.6, color: "#2A2015" }}>
          {preview.overview}
        </p>
        {preview.scanned && (
          <p style={{ fontFamily: FONT_BODY, fontSize: "13.5px", lineHeight: 1.5, color: "#5a5a5a", marginTop: "8px" }}>
            This agenda was posted as a scanned image and read by software, so check figures and names against the original.
          </p>
        )}

        {items.length > 0 && (
          <ul style={{ listStyle: "none", marginTop: "12px" }}>
            {items.map((it, k) => {
              const action = _PREVIEW_ACTIONS[it.action] || _PREVIEW_ACTIONS.discussion;
              return (
                <li key={k} style={{
                  display: "flex", alignItems: "flex-start", gap: "10px",
                  padding: "9px 0", borderTop: `1px solid ${RULE}`,
                }}>
                  <span style={{
                    flexShrink: 0, minWidth: "76px", marginTop: "1px",
                    padding: "3px 6px 2px",
                    fontFamily: FONT_DISPLAY,
                    fontSize: "12.5px", letterSpacing: "0.1em", lineHeight: 1.2,
                    textAlign: "center", whiteSpace: "nowrap",
                    background: action.strong ? INK : "transparent",
                    color:      action.strong ? "#fff" : "#4a4a4a",
                    border:     `1px solid ${action.strong ? INK : "#5a5a5a"}`,
                  }}>{action.label}</span>
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ fontFamily: FONT_BODY, fontSize: "16px", fontWeight: 600, lineHeight: 1.4, color: INK }}>
                      {it.item}
                    </div>
                    {it.why && (
                      <div style={{ fontFamily: FONT_BODY, fontSize: "15px", lineHeight: 1.55, color: "#2A2015", marginTop: "2px" }}>
                        {it.why}
                      </div>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        )}

        {(preview.publicComment || preview.closedSession) && (
          <div style={{
            borderTop: `1px solid ${RULE}`,
            marginTop: items.length > 0 ? 0 : "12px", paddingTop: "10px",
            fontFamily: FONT_BODY, fontSize: "15px", fontWeight: 600, lineHeight: 1.6, color: INK,
          }}>
            {preview.publicComment && <p>Residents can speak at this meeting</p>}
            {preview.closedSession && <p>Includes a closed session</p>}
          </div>
        )}

        <p style={{
          borderTop: `1px solid ${RULE}`,
          marginTop: (items.length > 0 && !preview.publicComment && !preview.closedSession) ? 0 : "10px",
          paddingTop: "10px",
          fontFamily: FONT_BODY, fontSize: "13.5px", lineHeight: 1.6, color: "#5a5a5a",
        }}>
          Drafted by software from the posted agenda{draftedOn ? ` on ${draftedOn}` : ""}. Agendas change; check{" "}
          {url
            ? <a href={url} target="_blank" rel="noopener noreferrer"
                data-agenda-preview="link"
                // Inline vertical padding grows the tap area without moving lines.
                style={{ color: INK, fontWeight: 600, textDecoration: "underline", padding: "13px 0" }}>the official agenda</a>
            : "the official agenda"}
          .
        </p>
      </div>
    </div>
  );
}

// Older meetings. The list above holds the newest meetings; every earlier one
// keeps its own page, and data/archive.json has one short row for each. That
// file is fetched the first time a reader searches or asks to browse, never on
// page load, and the same search terms, board filter and an issue filter run
// over it. A row opens the meeting's permanent page.
const OLDER_STEP = 25;
let _archiveLoad = null;                     // one fetch per visit

function _loadArchive() {
  if (!_archiveLoad) {
    _archiveLoad = fetch(DATA_URL + "data/archive.json")
      .then(r => { if (!r.ok) throw new Error(String(r.status)); return r.json(); })
      .then(rows => (Array.isArray(rows) ? rows : []))
      .catch(e => { _archiveLoad = null; throw e; });
  }
  return _archiveLoad;
}

function _archiveBlob(r, issueLabels) {
  if (!r._blob) {
    const src = SOURCE_CONFIG[r.source];
    r._blob = [
      r.title, r.committee, r.overview, r.text, (r.topics || []).join(" "),
      (r.issues || []).map(k => issueLabels[k] || "").join(" "), src ? src.label : "",
      new Date(r.date + "T00:00:00").toLocaleDateString("en-US", { month: "long", day: "numeric", year: "numeric" }),
    ].filter(Boolean).join(" \n ").toLowerCase();
  }
  return r._blob;
}

function OlderMeetings({ search, sourceFilter }) {
  const [open, setOpen]       = useState(false);
  const [load, setLoad]       = useState({ status: "idle", rows: [] });
  const [issue, setIssue]     = useState("all");
  const [shown, setShown]     = useState(OLDER_STEP);
  const [attempt, setAttempt] = useState(0);
  const query  = (search || "").trim().toLowerCase();
  const active = open || query !== "";

  // Depends on `active` and `attempt` only: with the load status among the
  // dependencies, setting "loading" re-ran the effect and its cleanup threw
  // the answer away.
  useEffect(() => {
    if (!active) return undefined;
    let cancelled = false;
    setLoad(l => (l.status === "ready" ? l : { status: "loading", rows: [] }));
    _loadArchive()
      .then(rows => { if (!cancelled) setLoad({ status: "ready", rows }); })
      .catch(() => { if (!cancelled) setLoad({ status: "error", rows: [] }); });
    return () => { cancelled = true; };
  }, [active, attempt]);
  // A new search or filter starts the list over from the top.
  useEffect(() => { setShown(OLDER_STEP); }, [query, sourceFilter, issue]);

  const label = { fontFamily: FONT_DISPLAY, fontSize: "12px", letterSpacing: "0.16em", color: "#5a5a5a" };
  if (!active) {
    return (
      <button type="button" onClick={() => { track("Archive", { action: "browse" }); setOpen(true); }} style={{
        display: "block", width: "100%", padding: "14px", cursor: "pointer", textAlign: "center",
        background: CREAM, border: "none", borderTop: `2px solid ${RULE}`,
        fontFamily: FONT_DISPLAY, fontSize: "13.5px", letterSpacing: "0.16em", color: TEAL,
      }}>
        BROWSE OLDER MEETINGS <span aria-hidden="true">▾</span>
      </button>
    );
  }

  const issueLabels = Object.fromEntries(ISSUES.map(i => [i.key, i.label]));
  const onList = new Set(MEETINGS.map(m => m.id));
  const terms  = query ? query.split(/\s+/) : [];
  const rows   = load.rows.filter(r =>
    SOURCE_CONFIG[r.source] && !onList.has(r.id)
    && sourceMatches(sourceFilter, r.source)
    && (issue === "all" || (r.issues || []).includes(issue))
    && terms.every(t => _archiveBlob(r, issueLabels).includes(t)));

  return (
    <section aria-label="Older meetings" style={{ borderTop: `2px solid ${RULE}`, background: CREAM }}>
      <div style={{ padding: "12px 14px 10px", display: "flex", alignItems: "center", justifyContent: "space-between", gap: "10px", flexWrap: "wrap" }}>
        <div style={label} role="status">
          OLDER MEETINGS
          {load.status === "ready" && <> · {rows.length} {query || issue !== "all" || sourceFilter !== "all" ? (rows.length === 1 ? "MATCH" : "MATCHES") : "IN THE ARCHIVE"}</>}
        </div>
        {ISSUES.length > 0 && (
          <select value={issue} aria-label="Filter older meetings by issue"
            onChange={e => { track("Archive", { action: "issue", issue: e.target.value }); setIssue(e.target.value); }}
            style={{ fontFamily: FONT_BODY, fontSize: "13.5px", padding: "4px 6px", border: `1px solid ${RULE}`, background: "#fff", color: INK, maxWidth: "100%" }}>
            <option value="all">All issues</option>
            {ISSUES.map(i => <option key={i.key} value={i.key}>{i.label}</option>)}
          </select>
        )}
      </div>
      {load.status === "loading" && (
        <div style={{ padding: "4px 14px 16px", fontFamily: FONT_BODY, fontSize: "15px", color: "#5a5a5a" }}>Loading older meetings…</div>
      )}
      {load.status === "error" && (
        <div role="alert" style={{ padding: "4px 14px 16px", fontFamily: FONT_BODY, fontSize: "15px", color: "#5a5a5a" }}>
          Older meetings could not be loaded.{" "}
          <button type="button" onClick={() => setAttempt(n => n + 1)}
            style={{ background: "none", border: "none", padding: 0, cursor: "pointer", color: TEAL, fontFamily: FONT_BODY, fontSize: "15px", textDecoration: "underline" }}>
            Try again
          </button>
        </div>
      )}
      {load.status === "ready" && rows.length === 0 && (
        <div style={{ padding: "4px 14px 16px", fontFamily: FONT_BODY, fontSize: "15px", color: "#5a5a5a" }}>
          No older meetings match.
        </div>
      )}
      {rows.slice(0, shown).map(r => {
        const src = SOURCE_CONFIG[r.source];
        const when = new Date(r.date + "T00:00:00")
          .toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" }).toUpperCase();
        const body = (
          <>
            <div style={{ fontFamily: FONT_DISPLAY, fontSize: "12.5px", letterSpacing: "0.12em", color: "#5a5a5a" }}>
              {when}{" · "}<span style={{ color: src.accent }}>{src.label.toUpperCase()}</span>
              {r.agendaOnly && <>{" · "}AGENDA ONLY</>}
            </div>
            <div style={{ fontFamily: FONT_HEADLINE, fontWeight: 700, fontSize: "16px", color: INK, margin: "2px 0 3px" }}>{r.title}</div>
            <div style={{
              fontFamily: FONT_BODY, fontSize: "14px", color: "#444", lineHeight: 1.45,
              display: "-webkit-box", WebkitLineClamp: 3, WebkitBoxOrient: "vertical", overflow: "hidden",
            }}>{r.overview}</div>
          </>
        );
        const rowStyle = { display: "block", padding: "10px 14px", background: "#fff", borderTop: `1px solid ${RULE}`, textDecoration: "none" };
        return r.page ? (
          <a key={r.id} href={`${BASE_URL}meetings/${r.id}/`} target="_blank" rel="noreferrer" style={rowStyle}
            onClick={() => track("Archive", { action: "open", source: r.source })}>{body}</a>
        ) : (
          <div key={r.id} style={rowStyle}>{body}</div>
        );
      })}
      {rows.length > shown && (
        <button type="button" onClick={() => setShown(n => n + OLDER_STEP)} style={{
          display: "block", width: "100%", padding: "12px", cursor: "pointer", textAlign: "center",
          background: CREAM, border: "none", borderTop: `1px solid ${RULE}`,
          fontFamily: FONT_DISPLAY, fontSize: "12.5px", letterSpacing: "0.14em", color: TEAL,
        }}>
          SHOW {Math.min(OLDER_STEP, rows.length - shown)} MORE
        </button>
      )}
    </section>
  );
}

// "Your chance to speak": upcoming meetings in the next CHANCE_DAYS days whose
// posted agenda has a public hearing or a public comment period, read from the
// agenda preview. Hearings come first; they are the rarer and the more pointed.
// A preview written before previews listed hearings falls back to its items.
const CHANCE_DAYS = 8;

function _chances(sourceKey, today) {
  const out = [];
  for (const j of JURISDICTIONS) {
    if (!sourceMatches(sourceKey, j.key)) continue;
    for (const ev of UPCOMING[j.key] || []) {
      const p = ev.preview;
      if (!p || ev.date < today || _daysBefore(ev.date, today) > CHANCE_DAYS) continue;
      const hearings = Array.isArray(p.hearings) && p.hearings.length
        ? p.hearings
        : (p.items || []).filter(it => it.action === "hearing").map(it => it.item);
      if (hearings.length || p.publicComment) out.push({ ev, hearings });
    }
  }
  return out.sort((a, b) =>
    (b.hearings.length > 0) - (a.hearings.length > 0)
    || a.ev.date.localeCompare(b.ev.date) || _clock(a.ev.time) - _clock(b.ev.time));
}

function ChancesToSpeak({ sourceKey, today, dateLabel }) {
  const [showAll, setShowAll] = useState(false);
  const chances = _chances(sourceKey, today);
  if (!chances.length) return null;
  // Hearings are always shown. Comment periods are on most agendas, so they
  // sit behind one line until asked for; otherwise the section fills a phone.
  const withHearing = chances.filter(c => c.hearings.length > 0);
  const commentOnly = chances.filter(c => c.hearings.length === 0);
  const shown = showAll ? chances : withHearing;
  return (
    <section aria-label="Your chance to speak" style={{
      margin: "12px 14px 6px", background: "#fff",
      border: `1px solid ${RULE}`, borderLeft: `4px solid ${TEAL}`,
    }}>
      <div style={{ padding: "10px 12px 8px", borderBottom: `1px solid ${RULE}` }}>
        <div style={{ fontFamily: FONT_DISPLAY, fontSize: "15px", letterSpacing: "0.16em", color: INK }}>
          YOUR CHANCE TO SPEAK
        </div>
        <div style={{ fontFamily: FONT_BODY, fontSize: "13.5px", color: "#5a5a5a", marginTop: "3px", lineHeight: 1.45 }}>
          {withHearing.length === 0
            ? `No public hearings are on agendas in the next ${CHANCE_DAYS} days.`
            : `Public hearings on agendas in the next ${CHANCE_DAYS} days.`}
          {" "}Each board sets its own rules for speaking, so check the agenda first.
        </div>
      </div>
      {shown.map(({ ev, hearings }, i) => {
        const src = SOURCE_CONFIG[ev.source];
        const body = (
          <>
            <div style={{ fontFamily: FONT_DISPLAY, fontSize: "12.5px", letterSpacing: "0.12em", color: "#5a5a5a" }}>
              {dateLabel(ev.date)}{ev.time ? ` · ${ev.time}` : ""}{" · "}
              <span style={{ color: src.accent }}>{src.label.toUpperCase()}</span>
            </div>
            <div style={{ fontFamily: FONT_HEADLINE, fontWeight: 700, fontSize: "16px", color: INK, margin: "2px 0 3px" }}>
              {ev.name}
            </div>
            {hearings.map((h, hi) => (
              <div key={hi} style={{ fontFamily: FONT_BODY, fontSize: "14px", color: "#333", lineHeight: 1.45 }}>
                <strong>Public hearing:</strong> {h}
              </div>
            ))}
            {hearings.length === 0 && (
              <div style={{ fontFamily: FONT_BODY, fontSize: "14px", color: "#333" }}>Public comment period</div>
            )}
          </>
        );
        const rowStyle = {
          display: "block", padding: "9px 12px", textDecoration: "none",
          borderTop: i === 0 ? "none" : `1px solid ${RULE}`,
        };
        return ev.url ? (
          <a key={`${ev.source}-${ev.date}-${i}`} href={ev.url} target="_blank" rel="noreferrer" style={rowStyle}
            onClick={() => track("Chance To Speak", {
              source: ev.source, kind: hearings.length ? "hearing" : "comment",
              days_before: _daysBefore(ev.date, today),
            })}>
            {body}
          </a>
        ) : (
          <div key={`${ev.source}-${ev.date}-${i}`} style={rowStyle}>{body}</div>
        );
      })}
      {commentOnly.length > 0 && (
        <button type="button" aria-expanded={showAll} onClick={() => setShowAll(s => !s)} style={{
          display: "block", width: "100%", padding: "8px 12px", cursor: "pointer",
          background: CREAM, border: "none", borderTop: shown.length ? `1px solid ${RULE}` : "none",
          fontFamily: FONT_DISPLAY, fontSize: "12.5px", letterSpacing: "0.14em", color: TEAL, textAlign: "left",
        }}>
          {showAll
            ? "HIDE PUBLIC COMMENT PERIODS"
            : `PUBLIC COMMENT IS ON THE AGENDA AT ${commentOnly.length} ${withHearing.length ? "MORE " : ""}MEETING${commentOnly.length === 1 ? "" : "S"}`}
          {" "}<span aria-hidden="true">{showAll ? "▴" : "▾"}</span>
        </button>
      )}
    </section>
  );
}

function UpcomingMeetings({ isMobile }) {
  const [upFilter, setUpFilter]       = useState("all");
  const [calOpen,  setCalOpen]        = useState(null);  // ev key with open dropdown
  const [openPreviews, setOpenPreviews] = useState({});  // _previewKey(ev) -> true
  // Local date, not toISOString() — the UTC date rolls over at 7 PM Central,
  // which made today's (mostly evening!) meetings vanish from Upcoming.
  const today = new Date().toLocaleDateString("en-CA");

  const allUpcoming = JURISDICTIONS
    .filter(j => sourceMatches(upFilter, j.key))
    .flatMap(j => UPCOMING[j.key] || [])
    .filter(e => e.date >= today)
    .sort((a, b) => a.date.localeCompare(b.date) || _clock(a.time) - _clock(b.time));

  const grouped = allUpcoming.reduce((acc, ev) => {
    const key = ev.date;
    if (!acc[key]) acc[key] = [];
    acc[key].push(ev);
    return acc;
  }, {});

  const tomorrow = new Date(Date.now() + 86400000).toLocaleDateString("en-CA");

  const dateLabel = (dateStr) => {
    if (dateStr === today) return "TODAY";
    if (dateStr === tomorrow) return "TOMORROW";
    const d = new Date(dateStr + "T00:00:00");
    return d.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric" }).toUpperCase();
  };

  // "Agenda Preview" is a grant-reporting metric: it fires here, in the click
  // handler, on the closed → open transition only — never from an effect or a
  // state updater (StrictMode runs both twice) and never on close.
  const togglePreview = (ev) => {
    const key     = _previewKey(ev);
    const opening = !openPreviews[key];
    if (opening) {
      track("Agenda Preview", { source: ev.source, days_before: _daysBefore(ev.date, today) });
    }
    setOpenPreviews(prev => ({ ...prev, [key]: opening }));
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", flex: 1, overflow: "hidden" }}>


      <div style={{ padding: "12px 14px 10px", borderBottom: `2px solid ${RULE}`, background: CREAM }}>


        <SourceFilter value={upFilter} onChange={setUpFilter} panel="upcoming" isMobile={isMobile} large
          style={{ marginBottom: "10px" }} />


        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
          <div style={{
            fontFamily: FONT_DISPLAY,
            fontSize: "12px", letterSpacing: "0.12em",
            color: "#5a5a5a", display: "flex", alignItems: "center", gap: "6px",
          }}>
            <span style={{ color: TEAL, fontSize: "12.5px" }}></span>
            {allUpcoming.length} MEETINGS SCHEDULED
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: "14px" }}>
            <a
              href={`webcal://${window.location.host}${BASE_URL}meetings.ics`}
              onClick={() => track("Outbound Link", { source: "all", kind: "CALENDAR SUBSCRIBE" })}
              title={`Subscribe: every upcoming meeting from all ${GOV_COUNT_WORD} governments, auto-updating in your calendar app`}
              style={{
                fontFamily: FONT_DISPLAY,
                fontSize: "12px", letterSpacing: "0.12em",
                color: TEAL, textDecoration: "none",
                display: "flex", alignItems: "center", gap: "4px",
              }}>
              <span aria-hidden="true" style={{ fontSize: "12.5px" }}>📅</span> SUBSCRIBE
            </a>
            {(() => {
              // Calendar destination follows the source filter so the link
              // doesn't always drop the reader on the first jurisdiction.
              const calLabel = CAL_URLS[upFilter] && upFilter !== "all" ? "FULL CALENDAR" : "FULL CALENDARS";
              return (
                <a href={CAL_URLS[upFilter] || CAL_URLS.all} target="_blank" rel="noreferrer"
                  style={{
                    fontFamily: FONT_DISPLAY,
                    fontSize: "12px", letterSpacing: "0.12em",
                    color: TEAL, textDecoration: "none",
                    display: "flex", alignItems: "center", gap: "4px",
                  }}>
                  {calLabel} <span aria-hidden="true" style={{ fontSize: "12.5px" }}>{"›"}</span>
                </a>
              );
            })()}
          </div>
        </div>
      </div>


      <div style={{ flex: 1, overflowY: "auto", WebkitOverflowScrolling: "touch" }} onClick={e => { if (calOpen) setCalOpen(null); }}>
        <ChancesToSpeak sourceKey={upFilter} today={today} dateLabel={dateLabel} />
        {Object.entries(grouped).slice(0, 12).map(([date, events]) => {
          const isToday    = date === today;
          const isTomorrow = date === tomorrow;
          const isImminent = isToday || isTomorrow;

          return (
            <div key={date}>

              <div style={{
                padding: "14px 14px 10px",
                background: CREAM,
                position: "relative",
                display: "flex", alignItems: "center", justifyContent: "center",
              }}>

                <div style={{
                  position: "absolute", left: "14px", right: "14px",
                  top: "50%", height: "1px",
                  background: isImminent ? INK : "#ccc",
                }} />

                <span style={{
                  position: "relative",
                  fontFamily:    FONT_DISPLAY,
                  fontSize:      isImminent ? "15px" : "13.5px",
                  letterSpacing: "0.2em",
                  color:         isImminent ? "#fff" : INK,
                  background:    isImminent ? INK : CREAM,
                  padding:       "3px 12px",
                }}>{dateLabel(date)}</span>
              </div>


              {events.map((ev, i) => {
                const src = SOURCE_CONFIG[ev.source];
                const evKey  = `${ev.date}-${i}`;
                const isOpen = calOpen === evKey;
                const evSrc  = SOURCE_CONFIG[ev.source];
                const evName = encodeURIComponent(ev.name);
                const evOrg  = evSrc ? evSrc.label : "";
                const evDesc = encodeURIComponent(ev.name + " - " + evOrg);
                const calcUrls = () => {
                  let h = 0; let m = 0;
                  if (ev.time) {
                    const tp = ev.time.split(":");
                    h = parseInt(tp[0], 10);
                    const ms = tp[1] ? tp[1].split(" ") : ["00","AM"];
                    m = parseInt(ms[0], 10);
                    const ap = (ms[1] || (ev.time.indexOf("PM") > -1 ? "PM" : "AM")).toUpperCase();
                    if (ap === "PM" && h !== 12) h += 12;
                    if (ap === "AM" && h === 12) h = 0;
                  }
                  const et = h * 60 + m + 90;
                  const eh = Math.floor(et / 60);
                  const em = et % 60;
                  const pad = (n) => (n < 10 ? "0" : "") + n;
                  const dd = ev.date.split("-").join("");
                  if (!ev.time) {
                    return {
                      google:  "https://calendar.google.com/calendar/render?action=TEMPLATE&text=" + evName + "&dates=" + dd + "/" + dd + "&details=" + evDesc,
                      outlook: "https://outlook.live.com/calendar/0/addevent?subject=" + evName + "&startdt=" + ev.date + "&enddt=" + ev.date + "&body=" + evDesc + "&allday=true",
                    };
                  }
                  const gS = dd + "T" + pad(h) + pad(m) + "00";
                  const gE = dd + "T" + pad(eh) + pad(em) + "00";
                  const oS = ev.date + "T" + pad(h) + ":" + pad(m) + ":00";
                  const oE = ev.date + "T" + pad(eh) + ":" + pad(em) + ":00";
                  return {
                    google:  "https://calendar.google.com/calendar/render?action=TEMPLATE&text=" + evName + "&dates=" + gS + "/" + gE + "&details=" + evDesc,
                    outlook: "https://outlook.live.com/calendar/0/addevent?subject=" + evName + "&startdt=" + oS + "&enddt=" + oE + "&body=" + evDesc,
                  };
                };
                const urls = calcUrls();
                const preview = ev.preview && ev.preview.overview ? ev.preview : null;
                const nameId  = `upcoming-name-${date}-${i}`;
                return (
                    <div key={i}>
                      <div style={{ position: "relative" }}>

                        <a href={ev.url} target="_blank" rel="noreferrer"
                          style={{ textDecoration: "none", display: "block" }}>
                          <div
                            style={{
                              padding: "10px 14px",
                              // With a preview, the rule moves below its toggle
                              // so the toggle reads as part of this meeting.
                              borderBottom: preview ? "none" : `1px solid ${RULE}`,
                              background: isOpen ? `${src.accent}12` : "#fff",
                              display: "flex", alignItems: "center", gap: "10px",
                              transition: "background 0.12s",
                            }}
                            onMouseEnter={e => { e.currentTarget.style.background = `${src.accent}12`; }}
                            onMouseLeave={e => { if (!isOpen) e.currentTarget.style.background = "#fff"; }}
                          >

                            <SourceAvatar
                              source={ev.source}
                              label={src.label}
                              size={28}
                              style={{
                                flexShrink: 0,
                                border: `1.5px solid ${src.accent}`,
                              }}
                            />


                            {/* paddingRight keeps the name clear of the + CAL
                                button, which is positioned over this row. */}
                            <div style={{ flex: 1, minWidth: 0, paddingRight: "48px" }}>
                              <div id={nameId} style={{
                                fontFamily: FONT_HEADLINE,
                                fontSize: "15px", fontWeight: 600,
                                color: INK, lineHeight: 1.3,
                                // Wrap to up to two lines instead of clipping to
                                // one, so long committee names show in full.
                                display: "-webkit-box", WebkitLineClamp: 2,
                                WebkitBoxOrient: "vertical", overflow: "hidden",
                              }}>{ev.name}</div>
                              <div style={{
                                display: "flex", alignItems: "center", gap: "6px", marginTop: "3px",
                              }}>
                                {ev.time && (
                                  <span style={{
                                    fontFamily: FONT_DISPLAY,
                                    fontSize: "12px", letterSpacing: "0.1em", color: "#5a5a5a",
                                  }}> {ev.time}</span>
                                )}
                                <span style={{
                                  fontFamily: FONT_DISPLAY,
                                  fontSize: "12px", letterSpacing: "0.1em",
                                  color: src.accent, fontWeight: 600,
                                }}>{src.label}</span>
                              </div>
                            </div>


                            <span aria-hidden="true" style={{ color: "#5a5a5a", fontSize: "16px", flexShrink: 0 }}>{"›"}</span>
                          </div>
                        </a>


                        <button
                          onClick={e => { e.stopPropagation(); setCalOpen(isOpen ? null : evKey); }}
                          style={{
                            position: "absolute",
                            right: "32px", top: "50%", transform: "translateY(-50%)",
                            background: isOpen ? src.accent : "transparent",
                            border: `1px solid ${isOpen ? src.accent : "#ddd"}`,
                            color: isOpen ? "#fff" : "#666",
                            fontFamily: FONT_DISPLAY,
                            fontSize: "11px", letterSpacing: "0.1em",
                            padding: "3px 8px",
                            cursor: "pointer",
                            transition: "all 0.15s",
                            zIndex: 2,
                            display: "flex", alignItems: "center", gap: "4px",
                          }}
                          onMouseEnter={e => { if (!isOpen) { e.currentTarget.style.borderColor = src.accent; e.currentTarget.style.color = src.accent; }}}
                          onMouseLeave={e => { if (!isOpen) { e.currentTarget.style.borderColor = "#ddd"; e.currentTarget.style.color = "#666"; }}}
                          aria-label={`Add ${ev.name} to calendar`}
                          aria-expanded={isOpen}
                          title="Add to calendar"
                        >
                          + CAL
                        </button>


                        {isOpen && (
                          <div style={{
                            position: "absolute",
                            right: "14px", top: "calc(100% - 1px)",
                            background: "#fff",
                            border: `1px solid ${RULE}`,
                            borderTop: `2px solid ${src.accent}`,
                            zIndex: 100,
                            minWidth: "160px",
                            boxShadow: "0 4px 12px rgba(0,0,0,0.1)",
                          }}>
                            <div style={{
                              fontFamily: FONT_DISPLAY,
                              fontSize: "11px", letterSpacing: "0.14em",
                              color: "#5a5a5a", padding: "7px 12px 5px",
                              borderBottom: `1px solid ${RULE}`,
                            }}>ADD TO CALENDAR</div>
                            {[
                              { label: "Google Calendar",      icon: BASE_URL + "assets/cal-google.png",  href: urls.google  },
                              { label: "Outlook / Office 365", icon: BASE_URL + "assets/cal-outlook.png", href: urls.outlook },
                            ].map(opt => (
                              <a
                                key={opt.label}
                                href={opt.href}
                                target="_blank"
                                rel="noreferrer"
                                onClick={() => setCalOpen(null)}
                                style={{
                                  display: "flex", alignItems: "center", gap: "8px",
                                  padding: "9px 12px",
                                  textDecoration: "none",
                                  borderBottom: `1px solid ${RULE}`,
                                  transition: "background 0.1s",
                                }}
                                onMouseEnter={e => e.currentTarget.style.background = CREAM}
                                onMouseLeave={e => e.currentTarget.style.background = "#fff"}
                              >
                                <img src={opt.icon} alt={opt.label} style={{ width: "16px", height: "16px", flexShrink: 0 }} />
                                <span style={{
                                  fontFamily: FONT_DISPLAY,
                                  fontSize: "12px", letterSpacing: "0.1em",
                                  color: INK,
                                }}>{opt.label}</span>
                              </a>
                            ))}
                          </div>
                        )}
                      </div>

                      {preview && (
                        <AgendaPreview
                          preview={preview}
                          url={ev.url}
                          accent={src.accent}
                          open={!!openPreviews[_previewKey(ev)]}
                          onToggle={() => togglePreview(ev)}
                          panelId={`agenda-preview-${date}-${i}`}
                          describedBy={nameId}
                        />
                      )}
                    </div>
                );
              })}
            </div>
          );
        })}
      </div>
    </div>
  );
}

// Deep-link helpers: keep `selected` in sync with the URL hash so individual
// meetings get shareable links (e.g. ".../#m/j64Gj2ean2k").
function _findByHash() {
  const m = window.location.hash.match(/^#m\/([\w-]+)$/);
  return m ? MEETINGS.find(x => x.id === m[1]) || null : null;
}

function _writeHash(meeting) {
  const next = meeting ? `#m/${meeting.id}` : "";
  if (window.location.hash !== next) {
    // history.replaceState avoids spamming the back-stack on each click.
    const url = window.location.pathname + window.location.search + next;
    window.history.replaceState(null, "", url);
  }
}

// ─── Sponsor CTA ─────────────────────────────────────────────────────────────
// Strip under the masthead inviting sponsorship inquiries. Clicking opens a
// dialog with a mailto link and a copy-email fallback so the reader can pick
// whichever path works in their environment. Rendered only when the instance
// defines a sponsor block.

function SponsorModal({ open, onClose, isMobile }) {
  const [copied, setCopied] = useState(false);

  // Reset the "copied" indicator each time the modal re-opens.
  useEffect(() => { if (open) setCopied(false); }, [open]);

  // Close on Escape.
  useEffect(() => {
    if (!open) return;
    const onKey = e => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  const mailto = `mailto:${SPONSOR.email}?subject=${encodeURIComponent(SPONSOR.subject)}&body=${encodeURIComponent(SPONSOR.body)}`;

  const copyEmail = async () => {
    try {
      await navigator.clipboard.writeText(SPONSOR.email);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      // Fallback for browsers without clipboard API (or insecure context).
      const ta = document.createElement("textarea");
      ta.value = SPONSOR.email;
      ta.style.position = "fixed";
      ta.style.left = "-9999px";
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand("copy"); setCopied(true); setTimeout(() => setCopied(false), 2000); } catch {}
      document.body.removeChild(ta);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="sponsor-modal-title"
      onClick={onClose}
      style={{
        position: "fixed", inset: 0, zIndex: 1000,
        background: "rgba(0,0,0,0.55)",
        display: "flex", alignItems: "center", justifyContent: "center",
        padding: "16px",
      }}
    >
      <div
        onClick={e => e.stopPropagation()}
        style={{
          background: CREAM,
          maxWidth: "440px", width: "100%",
          border: `1px solid ${RULE}`,
          boxShadow: "0 10px 40px rgba(0,0,0,0.25)",
          padding: isMobile ? "20px 18px" : "26px 28px",
          position: "relative",
        }}
      >
        <button
          type="button"
          onClick={onClose}
          aria-label="Close"
          style={{
            position: "absolute", top: "8px", right: "10px",
            background: "transparent", border: "none", cursor: "pointer",
            color: "#5a5a5a", fontSize: "22px", lineHeight: 1,
            width: "30px", height: "30px",
          }}
        >×</button>

        <div style={{
          fontFamily: FONT_DISPLAY,
          fontSize: "12.5px", letterSpacing: "0.18em",
          color: TEAL, marginBottom: "8px",
        }}>SPONSORSHIP</div>

        <h3 id="sponsor-modal-title" style={{
          fontFamily: FONT_HEADLINE,
          fontSize: isMobile ? "20px" : "22px",
          fontWeight: 700, color: INK, lineHeight: 1.25,
          margin: "0 0 12px",
        }}>Sponsor the Meeting Tracker</h3>

        <p style={{
          fontFamily: FONT_BODY,
          fontSize: "16px", lineHeight: 1.6, color: "#2A2015",
          margin: "0 0 18px",
        }}>
          Reach {INSTANCE.newsroom} readers who care about local
          government. Email us for placement options, audience details, and
          pricing.
        </p>

        <div style={{
          fontFamily: "'JetBrains Mono', Menlo, Consolas, monospace",
          fontSize: "15px", color: INK,
          background: "#fff", border: `1px solid ${RULE}`,
          padding: "8px 12px", marginBottom: "16px",
          wordBreak: "break-all",
        }}>{SPONSOR.email}</div>

        <div style={{ display: "flex", gap: "10px", flexWrap: "wrap" }}>
          <a
            href={mailto}
            onClick={() => onClose()}
            style={{
              flex: "1 1 0", minWidth: "150px",
              display: "inline-flex", alignItems: "center", justifyContent: "center",
              background: TEAL, color: "#fff", textDecoration: "none",
              fontFamily: FONT_DISPLAY,
              fontSize: "13.5px", letterSpacing: "0.14em",
              padding: "10px 14px",
              transition: "opacity 0.15s",
            }}
            onMouseEnter={e => e.currentTarget.style.opacity = "0.9"}
            onMouseLeave={e => e.currentTarget.style.opacity = "1"}
          >OPEN IN EMAIL CLIENT</a>
          <button
            type="button"
            onClick={copyEmail}
            style={{
              flex: "1 1 0", minWidth: "120px",
              border: `1px solid ${INK}`, background: "#fff", color: INK,
              fontFamily: FONT_DISPLAY,
              fontSize: "13.5px", letterSpacing: "0.14em",
              padding: "10px 14px",
              cursor: "pointer",
              transition: "all 0.15s",
            }}
            onMouseEnter={e => { e.currentTarget.style.background = INK; e.currentTarget.style.color = "#fff"; }}
            onMouseLeave={e => { e.currentTarget.style.background = "#fff"; e.currentTarget.style.color = INK; }}
          >{copied ? "COPIED!" : "COPY EMAIL"}</button>
        </div>
      </div>
    </div>
  );
}

function BookmarkButton({ isMobile }) {
  const [hint, setHint] = useState(false);
  // Browsers don't allow JS to add a bookmark directly (security). The reliable
  // path is to prompt the keyboard shortcut — and pressing it bookmarks the
  // TOP-LEVEL page (the newsroom page when embedded), which is what we want
  // for stickiness, since the shortcut targets the parent document, not this
  // iframe. Legacy IE's AddFavorite is tried first but is effectively dead.
  const isMac = /Mac|iPhone|iPad|iPod/.test(
    (typeof navigator !== "undefined" && (navigator.platform || navigator.userAgent)) || ""
  );
  const onClick = () => {
    track("Bookmark");
    try {
      if (typeof window !== "undefined" && window.external &&
          typeof window.external.AddFavorite === "function") {
        window.external.AddFavorite(window.location.href, document.title);
        return;
      }
    } catch (e) { /* fall through to the keyboard hint */ }
    setHint(true);
    setTimeout(() => setHint(false), 5000);
  };
  return (
    <div style={{ position: "relative" }}>
      <button
        onClick={onClick}
        aria-label="Bookmark this page"
        title="Bookmark this page"
        style={{
          display: "flex", alignItems: "center", gap: "5px",
          fontFamily: FONT_DISPLAY,
          fontSize: isMobile ? "12.5px" : "13.5px", letterSpacing: "0.1em",
          color: "#fff", background: "rgba(0,0,0,0.12)",
          border: "1px solid rgba(255,255,255,0.55)", borderRadius: "4px",
          padding: isMobile ? "4px 8px" : "5px 11px", cursor: "pointer",
          whiteSpace: "nowrap", lineHeight: 1,
        }}
      >
        <span aria-hidden="true" style={{ fontSize: isMobile ? "13.5px" : "15px" }}>★</span>
        {isMobile ? "SAVE" : "BOOKMARK"}
      </button>
      {hint && (
        <div role="status" style={{
          position: "absolute", top: "calc(100% + 6px)", right: 0, zIndex: 50,
          background: INK, color: "#fff",
          fontFamily: FONT_BODY, fontSize: "13.5px", lineHeight: 1.4,
          padding: "8px 11px", borderRadius: "5px", width: "max-content",
          maxWidth: "210px", boxShadow: "0 4px 14px rgba(0,0,0,0.28)",
        }}>
          Press <strong>{isMac ? "⌘ D" : "Ctrl + D"}</strong> to bookmark this page
          for quick access.
        </div>
      )}
    </div>
  );
}

function SponsorStrip({ isMobile }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <div style={{
        background: "#fff",
        borderBottom: `1px solid ${RULE}`,
        padding: isMobile ? "8px 16px" : "9px 24px",
        display: "flex", alignItems: "center", justifyContent: "center",
        gap: "10px", flexWrap: "wrap",
      }}>
        <span style={{
          fontFamily: FONT_BODY,
          fontSize: isMobile ? "13.5px" : "15px",
          color: "#3a3a3a", lineHeight: 1.4,
        }}>{SPONSOR.prompt}</span>
        <button
          type="button"
          onClick={() => setOpen(true)}
          style={{
            background: "transparent", border: "none", cursor: "pointer",
            fontFamily: FONT_DISPLAY,
            fontSize: isMobile ? "13.5px" : "15px", letterSpacing: "0.14em",
            color: TEAL, padding: "2px 4px",
            display: "inline-flex", alignItems: "center", gap: "4px",
          }}
          onMouseEnter={e => e.currentTarget.style.color = "#2f6660"}
          onMouseLeave={e => e.currentTarget.style.color = TEAL}
        >{SPONSOR.button} <span aria-hidden="true">{"→"}</span></button>
      </div>
      <SponsorModal open={open} onClose={() => setOpen(false)} isMobile={isMobile} />
    </>
  );
}

function Tracker() {
  const isMobile = useIsMobile();
  const [selected,    setSelected]    = useState(() => _findByHash());
  const [search,      setSearch]      = useState("");
  const [sourceFilter, setSourceFilter] = useState("all"); // "all" | jurisdiction key
  const [panelTab,     setPanelTab]     = useState("recent"); // "recent" | "upcoming"
  const chanceCount = _chances("all", new Date().toLocaleDateString("en-CA")).length;

  useEffect(() => {
    if (!isMobile && !selected) setSelected(MEETINGS[0]);
  }, [isMobile]);

  // Mirror selection into the URL hash.
  useEffect(() => { _writeHash(selected); }, [selected]);

  // Respond to external hash changes (back/forward, paste-link).
  useEffect(() => {
    const onHash = () => {
      const m = _findByHash();
      if (m) setSelected(m);
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const parseDate = (d) => new Date(d);

  const filtered = MEETINGS
    .filter(m => {
      const matchSource = sourceMatches(sourceFilter, m.source);
      if (!matchSearch(m, search)) return false;
      return matchSource;
    })
    .sort((a, b) => parseDate(b.date) - parseDate(a.date));

  // One card per meeting. A multi-part meeting shows up if any part matches
  // the filter/search, represented by its first matching part.
  const filteredIds = new Set(filtered.map(m => m.id));
  const seenParts   = new Set();
  const cards = [];
  for (const m of filtered) {
    const parts = PARTS_BY_ID[m.id];
    if (!parts) {
      cards.push({ meeting: m, parts: null });
    } else if (!seenParts.has(parts)) {
      seenParts.add(parts);
      cards.push({ meeting: parts.find(p => filteredIds.has(p.id)), parts });
    }
  }

  const showList   = !isMobile || !selected;
  const showDetail = !isMobile || !!selected;

  return (
    <>
      <style>{`
        * { box-sizing: border-box; margin: 0; padding: 0; }
        html, body { height: 100%; }
        body { background: ${CREAM}; -webkit-tap-highlight-color: transparent; }
        /* Webkit + Firefox scrollbar styling */
        ::-webkit-scrollbar { width: 4px; height: 4px; }
        ::-webkit-scrollbar-thumb { background: #ccc; border-radius: 2px; }
        * { scrollbar-width: thin; scrollbar-color: #ccc transparent; }
        /* The one-row source chips on a phone scroll by touch, with no bar. */
        .chip-scroll::-webkit-scrollbar { display: none; }
        .chip-scroll > button { flex-shrink: 0; }
        /* Visible keyboard focus ring on every interactive element. Inline
           styles override default outlines, so this needs !important. */
        button:focus-visible,
        a:focus-visible,
        input:focus-visible,
        [tabindex]:focus-visible {
          outline: 2px solid ${TEAL} !important;
          outline-offset: 2px;
          border-radius: 1px;
        }
        /* Agenda-preview controls sit on white and on the page background,
           where the primary ring is too faint; use ink there. */
        [data-agenda-preview]:focus-visible { outline-color: ${INK} !important; }
        button:focus:not(:focus-visible),
        a:focus:not(:focus-visible),
        input:focus:not(:focus-visible) { outline: none; }
      `}</style>

      <div style={{ display: "flex", flexDirection: "column", height: "100vh" }}>

        <header style={{ background: TEAL, flexShrink: 0, borderBottom: `3px solid ${HEADER_BORDER}` }}>
          <div style={{
            padding: isMobile ? "10px 16px 10px" : "12px 24px 12px",
            display: "flex", alignItems: "center", justifyContent: "space-between",
            borderBottom: "1px solid rgba(255,255,255,0.15)",
          }}>
            <a href={INSTANCE.newsroom_url} target="_blank" rel="noreferrer"
              style={{ display: "flex", alignItems: "center", gap: "14px", textDecoration: "none" }}>

              <img
                src={BASE_URL + THEME.logo}
                alt={INSTANCE.newsroom}
                style={{
                  width: isMobile ? "38px" : "52px",
                  height: isMobile ? "38px" : "52px",
                  borderRadius: "50%",
                  flexShrink: 0,
                  display: "block",
                }}
              />

              <div style={{ display: "flex", flexDirection: "column", gap: "1px" }}>
                <span style={{
                  fontFamily: FONT_HEADLINE,
                  fontSize: isMobile ? "17px" : "24px",
                  fontWeight: 800, color: "#fff",
                  letterSpacing: "-0.01em", whiteSpace: "nowrap",
                  lineHeight: 1.1,
                }}>
                  {INSTANCE.newsroom}
                </span>
                {INSTANCE.tagline && (
                  <span style={{
                    fontFamily: FONT_DISPLAY,
                    fontSize: isMobile ? "11px" : "12px",
                    letterSpacing: "0.14em",
                    color: "rgba(255,255,255,0.92)",
                    whiteSpace: "nowrap",
                  }}>{INSTANCE.tagline}</span>
                )}
              </div>
            </a>
            <div style={{ display: "flex", flexDirection: "column", alignItems: "flex-end", gap: "6px" }}>
              <BookmarkButton isMobile={isMobile} />
              <div style={{ fontFamily: FONT_DISPLAY, fontSize: isMobile ? "15px" : "17px", letterSpacing: "0.12em", color: "#fff" }}>
                {new Date().toLocaleDateString("en-US",{month:"short",day:"numeric",year:"numeric"}).toUpperCase()}
              </div>
            </div>
          </div>

          <h1 style={{ margin: 0, fontWeight: 400, padding: isMobile ? "7px 16px 10px" : "7px 24px 12px", display: "flex", alignItems: "baseline", gap: "10px", flexWrap: "wrap" }}>
            <span style={{ fontFamily: FONT_DISPLAY, fontSize: isMobile ? "20px" : "28px", color: "#fff", letterSpacing: "0.08em", lineHeight: 1 }}>{TITLE_LINE_1}</span>{" "}
            {TITLE_LINE_2 && (
              <span style={{ fontFamily: FONT_DISPLAY, fontSize: isMobile ? "20px" : "28px", color: "#fff", letterSpacing: "0.08em", lineHeight: 1 }}>{TITLE_LINE_2}</span>
            )}
          </h1>
        </header>

        {SPONSOR && <SponsorStrip isMobile={isMobile} />}

        <main style={{ display: "flex", flex: 1, overflow: "hidden", flexDirection: isMobile ? "column" : "row" }}>


          {showList && (
            <nav aria-label="Meetings list" style={{
              width: isMobile ? "100%" : "420px",
              minWidth: isMobile ? "unset" : "420px",
              background: "#fff",
              borderRight: isMobile ? "none" : `1px solid ${RULE}`,
              display: "flex", flexDirection: "column",
              flex: isMobile ? 1 : "unset", overflow: "hidden",
            }}>

              <div role="tablist" aria-label="Meetings panel" style={{ display: "flex", borderBottom: `2px solid #000`, flexShrink: 0, background: INK }}>
                {[
                  { key: "recent",   label: "Recent Meetings"    },
                  { key: "upcoming", label: "Upcoming Meetings"  },
                ].map(({ key, label }) => {
                  const active = panelTab === key;
                  return (
                    <button
                      key={key}
                      role="tab"
                      aria-selected={active}
                      onClick={() => setPanelTab(key)}
                      style={{
                        flex: 1, border: "none", cursor: "pointer",
                        fontFamily: FONT_DISPLAY,
                        fontSize: "13.5px", letterSpacing: "0.16em",
                        padding: "11px 0",
                        background: active ? "rgba(255,255,255,0.18)" : "transparent",
                        color: active ? "#fff" : "rgba(255,255,255,0.45)",
                        borderBottom: active ? "3px solid #fff" : "3px solid transparent",
                        transition: "all 0.15s",
                      }}
                      onMouseEnter={e => { if (!active) e.currentTarget.style.color = "rgba(255,255,255,0.75)"; }}
                      onMouseLeave={e => { if (!active) e.currentTarget.style.color = "rgba(255,255,255,0.45)"; }}
                    >{label.toUpperCase()}</button>
                  );
                })}
              </div>

              {panelTab === "recent" && <>

              <div style={{ padding: "12px 14px 10px", borderBottom: `2px solid ${RULE}`, background: CREAM }}>
                {chanceCount > 0 && (
                  <button type="button"
                    onClick={() => { track("Chance To Speak", { kind: "pointer" }); setPanelTab("upcoming"); }}
                    style={{
                      display: "block", width: "100%", textAlign: "left", cursor: "pointer",
                      background: "#fff", border: `1px solid ${RULE}`, borderLeft: `4px solid ${TEAL}`,
                      padding: "8px 10px", marginBottom: "10px",
                      fontFamily: FONT_DISPLAY, fontSize: "12.5px", letterSpacing: "0.12em", color: INK,
                    }}>
                    YOUR CHANCE TO SPEAK: {chanceCount} MEETING{chanceCount === 1 ? "" : "S"} IN THE NEXT {CHANCE_DAYS} DAYS{" "}
                    <span aria-hidden="true" style={{ color: TEAL }}>›</span>
                  </button>
                )}
                <h2 style={{ margin: "0 0 10px", fontWeight: 400, fontFamily: FONT_DISPLAY, fontSize: "12px", letterSpacing: "0.18em", color: "#5a5a5a" }}>RECENT MEETINGS</h2>
                <SourceFilter value={sourceFilter} onChange={setSourceFilter} panel="recent" isMobile={isMobile} />
                <div style={{ position: "relative" }}>
                  <input
                    type="search"
                    placeholder="Search topics, votes, projects..."
                    aria-label="Search meetings by topic, committee, or any text in the summaries"
                    value={search}
                    onChange={e => setSearch(e.target.value)}
                    style={{
                      width: "100%", padding: "8px 32px 8px 12px",
                      border: `1px solid ${RULE}`,
                      fontFamily: FONT_BODY,
                      fontSize: "17px", color: INK,
                      background: "#fff", outline: "none",
                    }}
                    onFocus={e => e.target.style.borderColor=TEAL}
                    onBlur={e => e.target.style.borderColor=RULE}
                  />
                  {search && (
                    <button
                      type="button"
                      onClick={() => setSearch("")}
                      aria-label="Clear search"
                      style={{
                        position: "absolute", right: "6px", top: "50%", transform: "translateY(-50%)",
                        width: "22px", height: "22px",
                        background: "transparent", border: "none", cursor: "pointer",
                        color: "#5a5a5a", fontSize: "18px", lineHeight: 1,
                        display: "flex", alignItems: "center", justifyContent: "center",
                      }}
                    >×</button>
                  )}
                </div>
              </div>


              <div style={{ flex: 1, overflowY: "auto", WebkitOverflowScrolling: "touch", minHeight: 0 }}>
                {cards.length === 0
                  ? (
                    <div style={{ padding: "32px 18px", color: "#5a5a5a", fontFamily: FONT_BODY, fontSize: "16px", lineHeight: 1.55, textAlign: "center" }}>
                      <div style={{ fontFamily: FONT_DISPLAY, fontSize: "15px", letterSpacing: "0.14em", color: "#5a5a5a", marginBottom: "8px" }}>NO MATCHES</div>
                      {search
                        ? <>No recent meetings match <em>&ldquo;{search}&rdquo;</em>. Older meetings are searched below.</>
                        : sourceFilter !== "all"
                          ? <>No recent meetings yet for this source. Check back after the next scheduled meeting.</>
                          : <>No recent meetings have been summarized yet.</>}
                    </div>
                  )
                  : cards.map(({ meeting: m, parts }) => {
                    const holdsSelection = parts ? parts.some(p => p.id === selected?.id) : selected?.id === m.id;
                    return (
                      <MeetingCard key={m.id} meeting={m} parts={parts}
                        onClick={(mm) => {
                          track("Meeting Opened", { source: mm.source, committee: mm.committee });
                          // Re-clicking a multi-part card keeps the part being read.
                          if (!holdsSelection) setSelected(mm);
                        }}
                        active={!isMobile && holdsSelection} />
                    );
                  })
                }
                <OlderMeetings search={search} sourceFilter={sourceFilter} />
              </div>

              </>}

              {panelTab === "upcoming" && (
                <UpcomingMeetings isMobile={isMobile} />
              )}


              <div style={{ padding: "10px 14px 12px", borderTop: `1px solid ${RULE}`, background: CREAM }}>
                <div style={{ fontFamily: FONT_DISPLAY, fontSize: "11px", letterSpacing: "0.12em", color: "#5a5a5a", marginBottom: "5px" }}>
                  {NEW_COUNT} NEW <span aria-hidden="true">·</span> {MEETING_COUNT} TOTAL
                  {BUILD_STAMP && <> <span aria-hidden="true">·</span> UPDATED {BUILD_STAMP}</>}
                </div>
                {ALERTS_URL && (
                  <div style={{ marginBottom: "6px" }}>
                    <a href={ALERTS_URL} target="_blank" rel="noreferrer"
                       onClick={() => track("Alert Signup", { source: "all" })}
                       style={{ fontFamily: FONT_BODY, fontSize: "13px", fontWeight: 600, color: "var(--primary-readable)", textDecoration: "underline" }}>
                      Get meeting alerts by email
                    </a>
                  </div>
                )}
                <div style={{ fontFamily: FONT_BODY, fontSize: "12px", color: "#666", lineHeight: 1.55 }}>
                  {/* A dozen linked names run to five lines and leave the list one card on a
                      laptop. From GROUP_FROM boards up the note counts them; the "How this
                      works" page, linked below, names each one. */}
                  Coverage of{" "}
                  {JURISDICTIONS.length >= GROUP_FROM && ABOUT_URL
                    ? <>{JURISDICTIONS.length} {JURISDICTIONS.some(x => _groupOf(x) === "Schools")
                        ? "local governments and school boards'" : "local governments'"}</>
                    : JURISDICTIONS.flatMap((j, i, arr) => {
                    const sc = SOURCE_CONFIG[j.key];
                    const link = (
                      <a key={j.key} href={sc.channel} target="_blank" rel="noreferrer"
                         style={{ color: sc.accent, textDecoration: "none", fontWeight: 600 }}>{sc.label}</a>
                    );
                    const sep = i < arr.length - 1 ? (i === arr.length - 2 ? ", and " : ", ") : "";
                    return sep ? [link, sep] : [link];
                  })}
                  {" "}meetings. Summaries are written from public agendas, recordings, minutes and vote records. They are not a substitute for official minutes.
                  {ABOUT_URL && <>
                    {" "}
                    <a href={ABOUT_URL} target="_blank" rel="noreferrer"
                       onClick={() => track("Outbound Link", { source: "all", kind: "HOW THIS WORKS" })}
                       style={{ color: "#555", textDecoration: "underline", whiteSpace: "nowrap" }}>How this works</a>
                  </>}
                </div>
                {/* A funder's credit, in the funder's approved wording
                    (instance.credit_line). Nothing is shown without one. */}
                {INSTANCE.credit_line && INSTANCE.credit_line.text && (
                  <div style={{ fontFamily: FONT_BODY, fontSize: "12px", color: "#666", lineHeight: 1.55, marginTop: "6px" }}>
                    {INSTANCE.credit_line.url
                      ? <a href={INSTANCE.credit_line.url} target="_blank" rel="noreferrer"
                          onClick={() => track("Outbound Link", { source: "all", kind: "CREDIT LINE" })}
                          style={{ color: "#555", textDecoration: "underline" }}>{INSTANCE.credit_line.text}</a>
                      : INSTANCE.credit_line.text}
                  </div>
                )}
              </div>
            </nav>
          )}

          {showDetail && (
            <section aria-label="Meeting summary" style={{ flex: 1, overflow: "hidden", display: "flex", flexDirection: "column" }}>
              {selected
                ? <SummaryDetail meeting={selected} onBack={() => setSelected(null)} isMobile={isMobile}
                    onSelectPart={setSelected}
                    onTopicClick={(t) => {
                      // Topic chip → filter the whole tracker by that topic via
                      // full-text search. Reset the source filter so matches
                      // from every jurisdiction show; on compact layouts jump
                      // back to the list so the results are visible.
                      setSearch(t);
                      setSourceFilter("all");
                      setPanelTab("recent");
                      if (isMobile) setSelected(null);
                    }} />
                : (
                  <div style={{ flex: 1, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", background: CREAM, gap: "14px", padding: "0 24px", textAlign: "center" }}>
                    <div style={{ fontFamily: FONT_DISPLAY, fontSize: "42px", letterSpacing: "0.08em", color: "#857c70", lineHeight: 1 }}>SELECT A MEETING</div>
                    <div style={{ fontFamily: FONT_BODY, fontSize: "16.5px", color: "#5a5a5a", maxWidth: "440px", lineHeight: 1.55 }}>
                      Pick a meeting from the list to read the agenda, key discussions, public comment, and recorded votes.
                    </div>
                  </div>
                )
              }
            </section>
          )}
        </main>
      </div>
    </>
  );
}

// ─── Boot ────────────────────────────────────────────────────────────────────
// Fetch instance.json + data/*.json in parallel, apply config, then mount the
// tracker. Fail loud: a missing or invalid required file renders a plain error
// screen naming it — no retries, no fallback data.

function BootLoading() {
  return (
    <div style={{
      height: "100%", minHeight: "100vh",
      display: "flex", alignItems: "center", justifyContent: "center",
      background: "var(--background, #fff)",
      fontFamily: "Georgia, serif", fontSize: "16.5px", color: "#5a5a5a",
    }}>Loading…</div>
  );
}

function BootError({ file }) {
  return (
    <div role="alert" style={{
      height: "100%", minHeight: "100vh",
      display: "flex", alignItems: "center", justifyContent: "center",
      background: "#fff", padding: "24px", textAlign: "center",
      fontFamily: "Georgia, serif", color: "#1a1a1a",
    }}>
      <div style={{ maxWidth: "520px" }}>
        <div style={{ fontSize: "18px", fontWeight: 700, marginBottom: "10px" }}>
          This tracker failed to start
        </div>
        <div style={{ fontSize: "16px", lineHeight: 1.6 }}>
          A required file could not be loaded:{" "}
          <code style={{ fontFamily: "monospace", background: "#f2f2f2", padding: "2px 6px" }}>{BASE_URL}{file}</code>
          <br />
          Check that the deployment includes this file at the site root.
        </div>
      </div>
    </div>
  );
}

// What a reader sees if drawing the tracker fails for a reason the checks
// above did not anticipate: a way to try again instead of an empty page.
function RenderError() {
  return (
    <div role="alert" style={{
      height: "100%", minHeight: "100vh",
      display: "flex", alignItems: "center", justifyContent: "center",
      background: "#fff", padding: "24px", textAlign: "center",
      fontFamily: "Georgia, serif", color: "#1a1a1a",
    }}>
      <div style={{ maxWidth: "520px" }}>
        <div style={{ fontSize: "18px", fontWeight: 700, marginBottom: "10px" }}>
          The meeting tracker could not be displayed
        </div>
        <div style={{ fontSize: "16px", lineHeight: 1.6, marginBottom: "16px" }}>
          Something went wrong while showing this page. Reloading usually fixes it.
        </div>
        <button type="button" onClick={() => window.location.reload()} style={{
          fontFamily: "Georgia, serif", fontSize: "16px", padding: "8px 18px", cursor: "pointer",
          background: "#1a1a1a", color: "#fff", border: "none",
        }}>Reload</button>
      </div>
    </div>
  );
}

class RenderGuard extends Component {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  componentDidCatch(error) { console.error("The tracker failed to render:", error); }
  render() { return this.state.failed ? <RenderError /> : this.props.children; }
}

export default function App() {
  const [boot, setBoot] = useState({ status: "loading" });

  useEffect(() => {
    let cancelled = false;
    const load = async (path) => {
      let res;
      try { res = await fetch(DATA_URL + path); } catch { throw new Error(path); }
      if (!res.ok) throw new Error(path);
      try { return await res.json(); } catch { throw new Error(path); }
    };
    Promise.all([
      load("instance.json"),
      load("data/meetings.json"),
      load("data/upcoming.json"),
    ])
      .then(([config, meetings, upcoming]) => {
        if (cancelled) return;
        try {
          _applyConfig(config, meetings, upcoming);
          setBoot({ status: "ready" });
        } catch (e) {
          setBoot({ status: "error", file: e.message });
        }
      })
      .catch(e => { if (!cancelled) setBoot({ status: "error", file: e.message }); });
    return () => { cancelled = true; };
  }, []);

  if (boot.status === "error") return <BootError file={boot.file} />;
  if (boot.status === "loading") return <BootLoading />;
  if (!IS_PREVIEW) return <RenderGuard><Tracker /></RenderGuard>;
  return (
    <>
      <RenderGuard><Tracker /></RenderGuard>
      <div role="status" style={{
        position: "fixed", bottom: "10px", left: "50%", transform: "translateX(-50%)",
        zIndex: 1000, pointerEvents: "none", whiteSpace: "nowrap",
        background: THEME.ink, color: THEME.background,
        fontFamily: "var(--font-display)", fontSize: "15px", letterSpacing: "0.12em",
        padding: "7px 14px", borderRadius: "4px", boxShadow: "0 1px 8px rgba(0,0,0,0.4)",
      }}>
        PREVIEW · NOT PUBLISHED · INCLUDES BOARDS UNDER REVIEW
      </div>
    </>
  );
}
