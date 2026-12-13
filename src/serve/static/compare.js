/* compare.js — Compare stacks Dashboard
 * Full client-side implementation of all charts from shared_viz_tool/app.py
 * Requires: Chart.js 4, PapaParse 5
 */
(function () {
"use strict";

// Chart.js globals — animation off (saves 300ms per chart) but DPR stays at the
// device default so retina charts keep their native sharpness.
if (typeof Chart !== "undefined" && Chart.defaults) {
  Chart.defaults.animation = false;
  Chart.defaults.responsive = true;
  Chart.defaults.maintainAspectRatio = false;
}

// ── Constants ──────────────────────────────────────────────────────────────────
// Cross-stack scan-window floor. The earliest detect-run date across all stacks
// was 2026-11-15 (Python / Java / Rust); JS-TS ran ~2026-11-16; Go was rerun
// 2026-12-05. To keep timeline/cumulative charts honest across stacks we cap
// any row's first_signal_at to this floor — a row whose AI adoption was only
// observable by Go's later scan is excluded from timeline aggregates so Go
// doesn't appear to gain adopters that others never had a chance to detect.
// See DESIGN_DECISIONS.md "Timeline cohort (H3 fix)" and the scan-parity note.
const GLOBAL_SCAN_CUTOFF = "2026-11-15";
function inScanWindow(r) {
  const fs = r._first_signal_at || "";
  return !fs || fs.slice(0, 10) <= GLOBAL_SCAN_CUTOFF;
}

const STACK_COLORS = {
  "TypeScript/JavaScript": "#F0A500",
  "Python":                "#3776AB",
  "Java":                  "#ED8B00",
  "Rust":                  "#CE422B",
  "C#":                    "#178600",
  "C++":                   "#00599C",
};
const PALETTE = [
  "#1d3557","#457b9d","#2a9d8f","#e9c46a","#f4a261",
  "#e76f51","#8ecae6","#6a994e","#bc4749","#a8dadc",
  "#264653","#d4a373","#588157","#c77dff","#f72585",
];
const INCOME_MAP = {
  "United States":"HIC","United Kingdom":"HIC","Germany":"HIC","France":"HIC",
  "Japan":"HIC","South Korea":"HIC","Australia":"HIC","Canada":"HIC",
  "Israel":"HIC","United Arab Emirates":"HIC","UAE":"HIC","Sweden":"HIC",
  "Switzerland":"HIC","Netherlands":"HIC","Denmark":"HIC","Singapore":"HIC",
  "Taiwan":"HIC","Belgium":"HIC","Norway":"HIC","Austria":"HIC",
  "Finland":"HIC","New Zealand":"HIC","Ireland":"HIC","Hong Kong":"HIC",
  "Italy":"HIC","Spain":"HIC","Portugal":"HIC","Czech Republic":"HIC",
  "Saudi Arabia":"HIC","Greece":"HIC","Cyprus":"HIC","Estonia":"HIC",
  "Latvia":"HIC","Lithuania":"HIC","Slovakia":"HIC","Slovenia":"HIC",
  "Luxembourg":"HIC",
  "China":"UMIC","Brazil":"UMIC","Turkey":"UMIC","Russia":"UMIC",
  "Mexico":"UMIC","Argentina":"UMIC","Thailand":"UMIC","Malaysia":"UMIC",
  "Colombia":"UMIC","Ukraine":"UMIC","South Africa":"UMIC","Poland":"UMIC",
  "Romania":"UMIC","Bulgaria":"UMIC","Serbia":"UMIC","Chile":"UMIC",
  "Egypt":"UMIC","Georgia":"UMIC","Kazakhstan":"UMIC","Uzbekistan":"UMIC",
  "Algeria":"UMIC","Tunisia":"UMIC","Hungary":"UMIC","Peru":"UMIC",
  "Venezuela":"UMIC","Ecuador":"UMIC","Azerbaijan":"UMIC",
  "Bosnia and Herzegovina":"UMIC","Albania":"UMIC","Jordan":"UMIC",
  "Armenia":"UMIC","Croatia":"UMIC",
  "India":"LMIC","Vietnam":"LMIC","Philippines":"LMIC","Indonesia":"LMIC",
  "Bangladesh":"LMIC","Pakistan":"LMIC","Nigeria":"LMIC","Ghana":"LMIC",
  "Kenya":"LMIC","Morocco":"LMIC","Sri Lanka":"LMIC","Nepal":"LMIC",
  "Ethiopia":"LMIC","Iran":"LMIC","Bolivia":"LMIC","Honduras":"LMIC",
  "Nicaragua":"LMIC","Senegal":"LMIC","Tanzania":"LMIC","Cameroon":"LMIC",
  "Palestine":"LMIC",
  "Rwanda":"LIC","Uganda":"LIC","Mali":"LIC","Niger":"LIC",
  "Mozambique":"LIC","Madagascar":"LIC",
};
// License buckets. `NOASSERTION` is GitHub's "has a LICENSE file but we can't
// map it to an SPDX ID" sentinel — kept separate so the chart distinguishes
// "no license file" (blank) from "unidentifiable license text".
const LICENSE_BUCKET_ORDER  = ["mit", "apache", "copyleft", "permissive_other", "noassertion", "none"];
const LICENSE_BUCKET_LABELS = {
  mit:             "MIT",
  apache:          "Apache-2.0",
  copyleft:        "Copyleft (GPL/AGPL/LGPL)",
  permissive_other:"Other Permissive (BSD/MPL/ISC/…)",
  noassertion:     "Unidentified (NOASSERTION)",
  none:            "No License",
};
const _COPYLEFT = new Set(["GPL-3.0","GPL-2.0","AGPL-3.0","LGPL-3.0","LGPL-2.1","LGPL-2.0","GPL-1.0"]);
const _PERMISSIVE_OTHER = new Set(["BSD-3-Clause","BSD-2-Clause","BSD-4-Clause","0BSD","MPL-2.0","ISC","Unlicense","CC0-1.0","MIT-0","Zlib","Artistic-2.0","BSL-1.0","WTFPL"]);
function licenseBucket(spdx) {
  const s = (spdx || "").trim();
  if (!s) return "none";
  if (s === "NOASSERTION") return "noassertion";
  if (s === "MIT") return "mit";
  if (s === "Apache-2.0") return "apache";
  if (_COPYLEFT.has(s)) return "copyleft";
  if (_PERMISSIVE_OTHER.has(s)) return "permissive_other";
  return "permissive_other"; // long tail — ~1% of rows
}
const INCOME_ORDER  = ["HIC","UMIC","LMIC","LIC"];
const INCOME_LABELS = {"HIC":"High Income","UMIC":"Upper-Middle","LMIC":"Lower-Middle","LIC":"Low Income"};
const INCOME_LABEL_TO_CODE = {
  "high income":         "HIC",
  "upper middle income": "UMIC",
  "upper-middle income": "UMIC",
  "lower middle income": "LMIC",
  "lower-middle income": "LMIC",
  "low income":          "LIC",
};
function incomeFromRow(row, country) {
  // Prefer the CSV-provided income_group (authoritative World Bank classification).
  // Fall back to the hardcoded country → tier map only when the column is absent.
  const raw = (row && row.income_group ? String(row.income_group) : "").trim().toLowerCase();
  if (raw && INCOME_LABEL_TO_CODE[raw]) return INCOME_LABEL_TO_CODE[raw];
  return country ? (INCOME_MAP[country] || null) : null;
}
const MENA_COUNTRIES = new Set([
  "Algeria","Bahrain","Egypt","Iran","Iraq","Israel","Jordan",
  "Kuwait","Lebanon","Libya","Morocco","Oman","Palestine",
  "Qatar","Saudi Arabia","Syria","Tunisia","Turkey",
  "United Arab Emirates","UAE","Yemen",
]);
const REGION_MAP = {
  "United States":"North America","Canada":"North America",
  "Mexico":"Latin America","Brazil":"Latin America","Argentina":"Latin America",
  "Colombia":"Latin America","Chile":"Latin America","Peru":"Latin America",
  "Venezuela":"Latin America","Ecuador":"Latin America",
  "Honduras":"Latin America","Nicaragua":"Latin America","Bolivia":"Latin America",
  "United Kingdom":"Western Europe","Germany":"Western Europe","France":"Western Europe",
  "Netherlands":"Western Europe","Spain":"Western Europe","Italy":"Western Europe",
  "Sweden":"Western Europe","Switzerland":"Western Europe","Belgium":"Western Europe",
  "Austria":"Western Europe","Denmark":"Western Europe","Finland":"Western Europe",
  "Norway":"Western Europe","Portugal":"Western Europe","Ireland":"Western Europe",
  "Luxembourg":"Western Europe",
  "Russia":"Eastern Europe","Poland":"Eastern Europe","Ukraine":"Eastern Europe",
  "Romania":"Eastern Europe","Czech Republic":"Eastern Europe","Hungary":"Eastern Europe",
  "Bulgaria":"Eastern Europe","Serbia":"Eastern Europe","Croatia":"Eastern Europe",
  "Slovakia":"Eastern Europe","Slovenia":"Eastern Europe","Estonia":"Eastern Europe",
  "Latvia":"Eastern Europe","Lithuania":"Eastern Europe",
  "Bosnia and Herzegovina":"Eastern Europe","Albania":"Eastern Europe",
  "Georgia":"Eastern Europe","Armenia":"Eastern Europe","Azerbaijan":"Eastern Europe",
  "Kazakhstan":"Eastern Europe","Uzbekistan":"Eastern Europe",
  "Egypt":"MENA","Israel":"MENA","Saudi Arabia":"MENA","Turkey":"MENA",
  "UAE":"MENA","United Arab Emirates":"MENA","Jordan":"MENA","Morocco":"MENA",
  "Tunisia":"MENA","Algeria":"MENA","Iran":"MENA","Iraq":"MENA",
  "Palestine":"MENA","Lebanon":"MENA","Qatar":"MENA","Kuwait":"MENA",
  "Bahrain":"MENA","Oman":"MENA","Libya":"MENA","Yemen":"MENA","Syria":"MENA",
  "Nigeria":"Sub-Saharan Africa","Kenya":"Sub-Saharan Africa","Ghana":"Sub-Saharan Africa",
  "South Africa":"Sub-Saharan Africa","Ethiopia":"Sub-Saharan Africa",
  "Tanzania":"Sub-Saharan Africa","Senegal":"Sub-Saharan Africa",
  "Cameroon":"Sub-Saharan Africa","Rwanda":"Sub-Saharan Africa","Uganda":"Sub-Saharan Africa",
  "Mali":"Sub-Saharan Africa","Niger":"Sub-Saharan Africa",
  "Mozambique":"Sub-Saharan Africa","Madagascar":"Sub-Saharan Africa",
  "India":"South Asia","Pakistan":"South Asia","Bangladesh":"South Asia",
  "Sri Lanka":"South Asia","Nepal":"South Asia",
  "China":"East Asia","Japan":"East Asia","South Korea":"East Asia",
  "Taiwan":"East Asia","Hong Kong":"East Asia",
  "Vietnam":"Southeast Asia","Indonesia":"Southeast Asia","Philippines":"Southeast Asia",
  "Malaysia":"Southeast Asia","Thailand":"Southeast Asia","Singapore":"Southeast Asia",
  "Australia":"Oceania","New Zealand":"Oceania",
};
const REGION_ORDER = [
  "North America","Western Europe","East Asia","South Asia",
  "Eastern Europe","Latin America","MENA","Southeast Asia","Sub-Saharan Africa","Oceania",
];
// Pricing classification — sourced from the AI Coding Agent Cost Codebook
// (operator-maintained xlsx; keyed by `category_default` column, i.e. the
// path most developers actually pay for, not the cheapest-possible path).
// Categories: C0 = $0 forever via local/open models; C1 = vendor free tier, capped,
// no expiry; C1-P = free for public/OSS repos only; C2 = student/verified-OSS free;
// C3 = metered (pay only API tokens, no sub); C4 = paid subscription required;
// C5 = enterprise/sales-only/discontinued; X = framework/registry, excluded;
// Unknown = unverified. Binary rule (per codebook Key sheet):
// FREE_CATS = {C0, C1, C1-P, C2}; PAID_CATS = {C3, C4, C5}; X/Unknown → ambiguous.
const FREE_CATS = new Set(["C0", "C1", "C1-P", "C2"]);
const PAID_CATS = new Set(["C3", "C4", "C5"]);
const AGENT_CATEGORY = {
  "abacus ai agent": { cat: "C4", conf: "H" },
  "abacus ai agent / coding agent": { cat: "C4", conf: "H" },
  "abacus ai coding agent": { cat: "C4", conf: "H" },
  "abacus.ai cli": { cat: "C4", conf: "H" },
  "aider": { cat: "C3", conf: "M" },
  "alibaba lingma": { cat: "C1", conf: "H" },
  "amazon q cli": { cat: "C1", conf: "H" },
  "amazon q ide": { cat: "C1", conf: "H" },
  "amp": { cat: "C1", conf: "M" },
  "archon": { cat: "C4", conf: "M" },
  "atlassian rovo cli": { cat: "C4", conf: "H" },
  "augment code": { cat: "C4", conf: "H" },
  "azure sre agent": { cat: "X", conf: "H" },
  "baidu comate": { cat: "C1", conf: "M" },
  "bmad-method": { cat: "X", conf: "M" },
  "builder.io fusion": { cat: "C1", conf: "H" },
  "cascade": { cat: "C4", conf: "H" },
  "charlie": { cat: "C4", conf: "L" },
  "claude code": { cat: "C4", conf: "H" },
  "cline": { cat: "C3", conf: "M" },
  "codebuddy": { cat: "C1", conf: "H" },
  "codebuff": { cat: "C1", conf: "H" },
  "codegen": { cat: "C5", conf: "H" },
  "coderabbit": { cat: "C1", conf: "H" },
  "codex": { cat: "C1", conf: "M" },
  "command code": { cat: "C4", conf: "M" },
  "copilot": { cat: "C1", conf: "H" },
  "copilotswe": { cat: "C1", conf: "H" },
  "crush": { cat: "C3", conf: "L" },
  "cubic": { cat: "C1", conf: "H" },
  "cursor": { cat: "C1", conf: "H" },
  "deepagent": { cat: "C4", conf: "H" },
  "deepseek harness": { cat: "C3", conf: "M" },
  "deepsource": { cat: "C1", conf: "H" },
  "devin / devin desktop": { cat: "C4", conf: "H" },
  "docker agent": { cat: "C3", conf: "H" },
  "factory": { cat: "C4", conf: "M" },
  "factory droid": { cat: "C4", conf: "M" },
  "fly": { cat: "C4", conf: "M" },
  "freebuff (codebuff lineage)": { cat: "C1", conf: "H" },
  "gajae-code": { cat: "C4", conf: "M" },
  "gemini": { cat: "C1", conf: "H" },
  "gemini cli": { cat: "C1", conf: "H" },
  "gemini code assist": { cat: "C1", conf: "H" },
  "gitai / graft": { cat: "X", conf: "L" },
  "github agentic workflows": { cat: "C1-P", conf: "M" },
  "gitlab duo agent platform": { cat: "C4", conf: "H" },
  "google antigravity / gemini code assist": { cat: "C1", conf: "H" },
  "goose": { cat: "C3", conf: "M" },
  "greptile": { cat: "C1", conf: "H" },
  "grok build": { cat: "C4", conf: "M" },
  "gru": { cat: "Unknown", conf: "L" },
  "herder": { cat: "C4", conf: "L" },
  "hermes agent": { cat: "C3", conf: "H" },
  "jcode": { cat: "C3", conf: "M" },
  "jules": { cat: "C1", conf: "H" },
  "junie": { cat: "C2", conf: "M" },
  "kilo code": { cat: "C1", conf: "M" },
  "kimi code": { cat: "C4", conf: "M" },
  "kimi code cli": { cat: "C4", conf: "M" },
  "kiro": { cat: "C1", conf: "H" },
  "kody ai": { cat: "C3", conf: "M" },
  "langchain open swe": { cat: "C3", conf: "M" },
  "langgraph": { cat: "X", conf: "M" },
  "letta code": { cat: "C3", conf: "H" },
  "lingma": { cat: "C1", conf: "H" },
  "lovable": { cat: "C1", conf: "H" },
  "manicode": { cat: "C1", conf: "H" },
  "microsoft amplifier": { cat: "C3", conf: "M" },
  "mistral vibe": { cat: "C4", conf: "H" },
  "odysseus": { cat: "X", conf: "L" },
  "oh my pi": { cat: "C3", conf: "M" },
  "oh-my-claudecode": { cat: "C4", conf: "H" },
  "ona": { cat: "C4", conf: "M" },
  "openclaw": { cat: "C3", conf: "H" },
  "opencode": { cat: "C1", conf: "H" },
  "opencodereview": { cat: "C3", conf: "M" },
  "openhands": { cat: "C3", conf: "M" },
  "openspec": { cat: "X", conf: "M" },
  "orca": { cat: "C4", conf: "M" },
  "paperclip": { cat: "C4", conf: "M" },
  "phoenix": { cat: "C4", conf: "M" },
  "phoenix.new (fly.io)": { cat: "C4", conf: "M" },
  "pi": { cat: "C3", conf: "H" },
  "plandex": { cat: "C3", conf: "M" },
  "pr-agent": { cat: "C3", conf: "M" },
  "prime agent": { cat: "C3", conf: "H" },
  "qoder (alibaba)": { cat: "C1", conf: "H" },
  "qodo": { cat: "C4", conf: "H" },
  "qwen coder": { cat: "C3", conf: "H" },
  "replit agent": { cat: "C1", conf: "H" },
  "roo code": { cat: "C3", conf: "M" },
  "roomote": { cat: "C4", conf: "M" },
  "rovo dev": { cat: "C4", conf: "H" },
  "ruler": { cat: "X", conf: "M" },
  "rulesync": { cat: "X", conf: "M" },
  "sentry seer": { cat: "C4", conf: "H" },
  "serena": { cat: "X", conf: "M" },
  "shelley": { cat: "C4", conf: "M" },
  "sketch": { cat: "C4", conf: "M" },
  "snarktank/ralph": { cat: "X", conf: "M" },
  "sourcery": { cat: "C1-P", conf: "H" },
  "speckit": { cat: "X", conf: "M" },
  "t3 code": { cat: "C4", conf: "H" },
  "taskmaster": { cat: "X", conf: "M" },
  "tessl": { cat: "X", conf: "M" },
  "trae": { cat: "C1", conf: "M" },
  "verdent": { cat: "C4", conf: "H" },
  "warp": { cat: "C1", conf: "M" },
  "windsurf": { cat: "C4", conf: "H" },
  "xiaomi mimo code": { cat: "C4", conf: "H" },
  "zoo code": { cat: "C3", conf: "M" },
};
// Sample-size floor: income-group cells with fewer than this many repos
// are rendered as "insufficient data" instead of a rate.
const MIN_INCOME_SAMPLE = 30;

// ── State ──────────────────────────────────────────────────────────────────────
const stacks  = [];   // [{label, filename, rows, enriched}]
const charts  = {};   // keyed by canvas id

// ── Persistence (IndexedDB) ────────────────────────────────────────────────────
const IDB_NAME = "e2e_compare";
const IDB_STORE = "stacks";
const IDB_KEY = "current";
function idbOpen() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(IDB_NAME, 1);
    req.onupgradeneeded = () => { req.result.createObjectStore(IDB_STORE); };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}
async function idbPut(value) {
  try {
    const db = await idbOpen();
    await new Promise((res, rej) => {
      const tx = db.transaction(IDB_STORE, "readwrite");
      tx.objectStore(IDB_STORE).put(value, IDB_KEY);
      tx.oncomplete = res; tx.onerror = () => rej(tx.error);
    });
    db.close();
  } catch (e) { console.warn("idb put failed", e); }
}
async function idbGet() {
  try {
    const db = await idbOpen();
    const value = await new Promise((res, rej) => {
      const tx = db.transaction(IDB_STORE, "readonly");
      const r = tx.objectStore(IDB_STORE).get(IDB_KEY);
      r.onsuccess = () => res(r.result);
      r.onerror = () => rej(r.error);
    });
    db.close();
    return value;
  } catch (e) { console.warn("idb get failed", e); return null; }
}
const _HAS_STACKS_KEY = "gc_compare_has_stacks";
function persistStacks() {
  const payload = stacks.map(s => ({ filename: s.filename, label: s.label, rows: s.rows, source: s.source, runId: s.runId }));
  idbPut(payload);
  try {
    if (payload.length) localStorage.setItem(_HAS_STACKS_KEY, "1");
    else localStorage.removeItem(_HAS_STACKS_KEY);
  } catch (_) {}
}
async function hydrateStacks() {
  const payload = await idbGet();
  if (Array.isArray(payload)) {
    for (const s of payload) {
      if (!s || !Array.isArray(s.rows) || !s.rows.length) continue;
      stacks.push({ filename: s.filename, label: s.label, rows: s.rows, enriched: s.rows.map(enrichRow), source: s.source, runId: s.runId });
    }
  }
  // Consume a one-shot "pending" upload (from Open in Compare stacks)
  const pending = await idbGetKey("pending");
  if (pending && pending.csvText) {
    const rows = await new Promise((res) => {
      Papa.parse(pending.csvText, { header: true, skipEmptyLines: true, complete: r => res(r.data) });
    });
    if (rows && rows.length) {
      const label = pending.label || inferLabel(rows, pending.filename || "pending.csv");
      stacks.push({
        filename: pending.filename || "pending.csv",
        label,
        rows,
        enriched: rows.map(enrichRow),
      });
      await idbDelKey("pending");
      persistStacks();
    }
  }
  return stacks.length > 0;
}

async function idbGetKey(key) {
  try {
    const db = await idbOpen();
    const value = await new Promise((res, rej) => {
      const tx = db.transaction(IDB_STORE, "readonly");
      const r = tx.objectStore(IDB_STORE).get(key);
      r.onsuccess = () => res(r.result);
      r.onerror = () => rej(r.error);
    });
    db.close();
    return value;
  } catch (e) { console.warn("idb getKey failed", e); return null; }
}
async function idbDelKey(key) {
  try {
    const db = await idbOpen();
    await new Promise((res, rej) => {
      const tx = db.transaction(IDB_STORE, "readwrite");
      tx.objectStore(IDB_STORE).delete(key);
      tx.oncomplete = res; tx.onerror = () => rej(tx.error);
    });
    db.close();
  } catch (e) { console.warn("idb delKey failed", e); }
}
let   filters = {
  selectedStacks: null,   // null = all; Set of labels when filtered
  perStackSub:   {},      // { stackLabel: { framework: Set<string>, ecosystem: Set<string> } }
  dateFrom: null,
  dateTo:   null,
  minCountry: 10,
  eco:      {},           // col → [allowed vals]
  adoptionLevels: null,   // null = all; Set of levels when filtered
  primaryAgents:  null,   // null = all; Set of agents when filtered
  archived:  "any",       // "any" | "only" | "exclude"
  active90:  "any",       // "any" | "only" | "exclude"
  topAgents:    8,
  topCountries: 10,
  heatmapN:     15,
  bumpN:        12,
  cumulN:       10,
  menaMin:      5,
  topDensity:   12,
  hideClaude:   false,
  hideGeneric:  false,
};

// ── Helpers ────────────────────────────────────────────────────────────────────
function wilsonCI(k, n) {
  if (n === 0) return { lo: 0, mid: 0, hi: 0 };
  const z = 1.96, p = k / n;
  const d = 1 + z * z / n;
  const c = (p + z * z / (2 * n)) / d;
  const s = (z * Math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / d;
  return { lo: Math.max(0, c - s), mid: c, hi: Math.min(1, c + s) };
}
function pct(v, dec) { return (v * 100).toFixed(dec === undefined ? 1 : dec) + "%"; }

function stackColor(label, fallbackIdx) {
  return STACK_COLORS[label] || PALETTE[(fallbackIdx || 0) % PALETTE.length];
}
function stackColorForLabel(label) {
  if (STACK_COLORS[label]) return STACK_COLORS[label];
  const idx = stacks.findIndex(s => s.label === label);
  return PALETTE[(idx < 0 ? 0 : idx) % PALETTE.length];
}

function getAdoptionLabel(row) {
  const lbl = (row.commit_adoption || row.adoption_label || "").trim().toLowerCase();
  if (lbl) return lbl;
  const lvl = (row.adoption_level || "").trim().toLowerCase();
  if (!lvl || lvl === "none") return "none";
  return "agentic";
}
function parseAgents(row) {
  const raw = (row.agents_found || row.agents || "").trim();
  if (!raw) return [];
  return raw.split("|").map(a => a.trim()).filter(Boolean);
}
function parsePipeList(val) {
  if (!val) return [];
  return String(val).split("|").map(s => s.trim()).filter(Boolean);
}
function toInt(v, fb) { const n = parseInt(v, 10); return isNaN(n) ? (fb == null ? null : fb) : n; }
function toFloat(v) { const n = parseFloat(v); return isNaN(n) ? null : n; }
const ADOPTION_DEPTH_ORDER   = ["none","latent","limited","consistent","pervasive"];
const ADOPTION_DEPTH_COLORS  = { none:"#E0E0E0", latent:"#FFE082", limited:"#FFB74D", consistent:"#64B5F6", pervasive:"#1565C0" };
const RECENCY_ORDER = ["≤7d","8–30d","31–90d","91–180d","180d+"];
function recencyBucket(days) {
  if (days == null || isNaN(days) || days < 0) return null;
  if (days <= 7)   return "≤7d";
  if (days <= 30)  return "8–30d";
  if (days <= 90)  return "31–90d";
  if (days <= 180) return "91–180d";
  return "180d+";
}
const COUNTRY_ALIASES = {
  "korea, rep.": "South Korea",
  "korea, dem. people's rep.": "North Korea",
  "turkiye": "Turkey",
  "türkiye": "Turkey",
  "viet nam": "Vietnam",
  "russian federation": "Russia",
  "iran, islamic rep.": "Iran",
  "egypt, arab rep.": "Egypt",
  "hong kong sar, china": "Hong Kong",
  "macao sar, china": "Macao",
  "czechia": "Czech Republic",
  "slovak republic": "Slovakia",
  "venezuela, rb": "Venezuela",
  "yemen, rep.": "Yemen",
  "syrian arab republic": "Syria",
  "lao pdr": "Laos",
  "myanmar": "Myanmar",
  "congo, dem. rep.": "DR Congo",
  "congo, rep.": "Congo",
  "cote d'ivoire": "Ivory Coast",
  "côte d'ivoire": "Ivory Coast",
  "gambia, the": "Gambia",
  "bahamas, the": "Bahamas",
  "west bank and gaza": "Palestine",
  "russia": "Russia",
  "south korea": "South Korea",
  "taiwan, province of china": "Taiwan",
  "tw": "Taiwan",
  "va": "Vatican",
  "holy see (vatican city state)": "Vatican",
  "brunei darussalam": "Brunei",
  "kyrgyz republic": "Kyrgyzstan",
  "cabo verde": "Cape Verde",
  "eswatini": "Swaziland",
  "north macedonia": "Macedonia",
  "timor-leste": "East Timor",
  "micronesia, fed. sts.": "Micronesia",
  "st. lucia": "Saint Lucia",
  "st. vincent and the grenadines": "Saint Vincent",
  "st. kitts and nevis": "Saint Kitts and Nevis",
  "somalia, fed. rep.": "Somalia",
  // Tiny territories without a World-Bank entry — raw ISO-3166 alpha-2 codes
  // leak through in the `country` column. Mapped to display names here.
  "aq": "Antarctica",
  "re": "Réunion",
  "pm": "Saint Pierre and Miquelon",
  "cx": "Christmas Island",
  "ax": "Åland Islands",
  "gs": "South Georgia",
  "mq": "Martinique",
  "eh": "Western Sahara",
};
function getCountry(row) {
  const raw = (row.country || row.inferred_country || "").trim();
  if (!raw || raw === "not_specified" || raw === "unknown") return null;
  const alias = COUNTRY_ALIASES[raw.toLowerCase()];
  return alias || raw;
}
function getMonth(row) {
  const d = (row.repo_created_at || "").trim().slice(0, 7);
  return d.length === 7 ? d : null;
}
function getAIDensity(row) {
  const v = parseFloat(row.commit_ratio != null ? row.commit_ratio : (row.ai_density != null ? row.ai_density : ""));
  return isNaN(v) ? null : Math.min(1, Math.max(0, v));
}
function classifyPricing(name) {
  const entry = AGENT_CATEGORY[name.trim().toLowerCase()];
  if (!entry) return "ambiguous";
  if (FREE_CATS.has(entry.cat)) return "free";
  if (PAID_CATS.has(entry.cat)) return "paid";
  return "ambiguous";
}

// Unified geo-confidence vocabulary across stacks.
// The Go pipeline emits coarse confidence ("high"/"medium"/"low"/"none");
// the JS/TS pipeline emits resolution-method tags ("name"/"region"/"weak"
// plus the rarer "exact-iso"/"gazetteer-city"/"geocoder"/"unmatched").
// Fold both into: strong / medium / weak / unresolved.
function geoTier(raw) {
  const v = (raw || "").trim().toLowerCase();
  if (!v || v === "none" || v === "unmatched" || v === "unknown") return "unresolved";
  if (v === "high" || v === "name" || v === "exact-iso" || v === "gazetteer-city" || v === "geocoder") return "strong";
  if (v === "medium" || v === "region") return "medium";
  if (v === "low" || v === "weak") return "weak";
  return "weak";
}
function densityBucket(d) {
  if (d === 0)      return "Config-only (0%)";
  if (d < 0.10)    return "Low (<10%)";
  if (d < 0.40)    return "Medium (10–40%)";
  if (d < 0.80)    return "High (40–80%)";
  return "Full (≥80%)";
}
const DENSITY_BUCKET_ORDER = ["Config-only (0%)","Low (<10%)","Medium (10–40%)","High (40–80%)","Full (≥80%)"];

function isClaudeAgent(name) {
  return !!name && String(name).toLowerCase().includes("claude");
}
function enrichRow(row) {
  const lbl = getAdoptionLabel(row);
  const country = getCountry(row);
  const lvl = (row.adoption_level || "").trim().toLowerCase();
  const aiPresent = String(row.agentic_present || "").trim().toLowerCase() === "true";
  // H2 fix: a repo's agent lists only contribute to per-agent charts when
  // the repo itself crossed the agentic_present threshold. Weak-evidence
  // rows (e.g. Generic-only, `codex/*` branch without commits) keep their
  // raw CSV values but don't pollute the dashboard's agent aggregations.
  const agentsAll = aiPresent ? parseAgents(row) : [];
  const nonClaudeAgents = agentsAll.filter(a => !isClaudeAgent(a));
  const primaryAgentOrig = aiPresent ? (row.primary_agent || "").trim() : "";
  const currentAll = aiPresent ? parsePipeList(row.current_agents) : [];
  const configuredAll = aiPresent ? parsePipeList(row.configured_agents) : [];
  // Headline "adoption" = any AI signal detected (agentic_present / has_signal).
  // The commit-ratio-based `commit_adoption` is retained in `_commit_adoption`
  // as an intensity axis (captured per-level in `_level`).
  const adopted = aiPresent;
  return Object.assign({}, row, {
    _lbl:          adopted ? "agentic" : "none",
    _adopted:      adopted,
    _lbl_orig:     adopted ? "agentic" : "none",
    _adopted_orig: adopted,
    _commit_adoption: lbl,
    _ai_present:   aiPresent,
    _agents_md_marker: String(row.agents_md_marker || "").trim().toLowerCase() === "true",
    _agents_md_only:   String(row.agents_md_only   || "").trim().toLowerCase() === "true",
    _country: country,
    _geo_confidence: (row.geo_confidence || "").trim().toLowerCase(),
    _geo_tier:       geoTier(row.geo_confidence),
    _region:  country ? (REGION_MAP[country] || null)   : null,
    _income:  incomeFromRow(row, country),
    _is_mena: country ? MENA_COUNTRIES.has(country)     : false,
    _month:   getMonth(row),
    _density: getAIDensity(row),
    _agents:  agentsAll,
    _agents_orig: agentsAll,
    _non_claude_agents: nonClaudeAgents,
    _has_non_claude: nonClaudeAgents.length > 0,
    _is_claude_primary: isClaudeAgent(primaryAgentOrig),
    // Depth ladder: non-adopted → "none"; adopted but no commit-level activity
    // (adoption_level=="none") → "latent"; else the commit-depth tier from
    // the detect pipeline.
    _level:       !adopted ? "none"
                           : (lvl && lvl !== "none" && ADOPTION_DEPTH_ORDER.includes(lvl) ? lvl : "latent"),
    _level_orig:  !adopted ? "none"
                           : (lvl && lvl !== "none" && ADOPTION_DEPTH_ORDER.includes(lvl) ? lvl : "latent"),
    _current:        currentAll,
    _current_orig:   currentAll,
    _configured:     configuredAll,
    _configured_orig: configuredAll,
    _primary_agent:       primaryAgentOrig,
    _primary_agent_orig:  primaryAgentOrig,
    _agent_count:   toInt(row.agent_count, 0),
    _agent_count_named: agentsAll.filter(a => a !== "Generic").length,
    _channels_count: toInt(row.channels_count, 0),
    _channels_fired: parsePipeList(row.channels_fired),
    _first_signal_days_ago: toInt(row.first_signal_days_ago, null),
    _history_coverage: toFloat(row.history_coverage),
    _semantics: parsePipeList(row.evidence_semantics),
    _frameworks:  parsePipeList(row.frameworks).flatMap(x => x.split(";").map(s => s.trim()).filter(Boolean)),
    _categories:  parsePipeList(row.categories).flatMap(x => x.split(";").map(s => s.trim()).filter(Boolean)),
    _package_json_count: toInt(row.package_json_count, null),
    _has_agents_md: String(row.has_agents_md || "").toLowerCase() === "true",
    _is_archived:   String(row.is_archived   || "").toLowerCase() === "true",
    _is_active_90d: ["1","true"].includes(String(row.is_active_last_90d || "").toLowerCase()),
    _repo_age_days:          toInt(row.repo_age_days, null),
    _age_at_adoption_days:   toInt(row.age_at_adoption_days, null),
    _days_since_push:        toInt(row.days_since_push, null),
    _first_signal_at:        (row.first_signal_at || "").trim(),
    _repo_created_at:        (row.repo_created_at || "").trim(),
    _authored_by_agent:      row.authored_commits_by_agent || "",
    _size_kb:                toFloat(row.size_kb),
    _commits:                toFloat(row.commits),
    _ecosystem_type:         (row.ecosystem_type || "").trim().toLowerCase(),
    _size_stratum:           (row.size_stratum || "").trim().toLowerCase(),
    _license_spdx:           (row.license_spdx || "").trim(),
    _license_bucket:         licenseBucket(row.license_spdx),
  });
}

// ── Filtered rows ──────────────────────────────────────────────────────────────
// Per-render memoization: cleared at the top of every renderActiveTab. Within a
// single render pass, chart functions call getFilteredRows() many times (20+);
// recomputing full row-filtering each time is the biggest render-cost hotspot.
let _filteredRowsCache = new Map();
function invalidateFilteredRowsCache() { _filteredRowsCache.clear(); }

// Yield to the browser between heavy sync blocks so the main thread stays
// interactive. Without this, tabs with 10+ charts block long enough to trigger
// Chrome's "page unresponsive" dialog.
let _exportFastMode = false;  // When true, mkChart skips non-highlight charts & yields are no-ops.
function yieldToBrowser() { return _exportFastMode ? Promise.resolve() : new Promise(r => setTimeout(r, 0)); }

function getFilteredRows(onlyStacks) {
  const cacheKey = onlyStacks ? ("S:" + onlyStacks.slice().sort().join("\u0001")) : "ALL";
  const cached = _filteredRowsCache.get(cacheKey);
  if (cached) return cached;
  const rows = [];
  // The "Adoption depth" sidebar filter redefines which repos count as adopted
  // for this render pass (so rate-of-adoption charts show the rate of the picked
  // depth across each bucket). It does NOT exclude rows — excluding non-matching
  // rows would make every rate chart show 100% because numerator and denominator
  // shrink together.
  const depthLevels = filters.adoptionLevels && filters.adoptionLevels.size
    ? filters.adoptionLevels : null;
  for (const s of stacks) {
    if (filters.selectedStacks && !filters.selectedStacks.has(s.label)) continue;
    if (onlyStacks && !onlyStacks.includes(s.label)) continue;
    const sub = filters.perStackSub[s.label] || {};
    const fwFilter   = sub.framework  && sub.framework.size  ? sub.framework  : null;
    const catFilter  = sub.category   && sub.category.size   ? sub.category   : null;
    const ecoFilter  = sub.ecosystem  && sub.ecosystem.size  ? sub.ecosystem  : null;
    if (!s.enriched) s.enriched = s.rows.map(enrichRow);
    for (const er of s.enriched) {
      er._stack = s.label;
      // Scan-parity cutoff (option B): drop rows whose only evidence of adoption
      // came from a later detect run than the cross-stack floor. Non-agentic rows
      // (no first_signal_at) pass through — they remain in denominators.
      if (!inScanWindow(er)) continue;
      if (filters.dateFrom && er._month && er._month < filters.dateFrom) continue;
      if (filters.dateTo   && er._month && er._month > filters.dateTo)   continue;
      // Per-stack sub-filters (framework/category/language/ecosystem — JS/TS only, real data)
      if (fwFilter) {
        if (!er._frameworks.length) continue;
        if (!er._frameworks.some(f => fwFilter.has(f))) continue;
      }
      if (catFilter) {
        if (!er._categories.length) continue;
        if (!er._categories.some(c => catFilter.has(c))) continue;
      }
      if (ecoFilter) {
        if (!er._ecosystem_type || !ecoFilter.has(er._ecosystem_type)) continue;
      }
      // Top-level enrichment filters
      if (filters.primaryAgents && filters.primaryAgents.size &&
          !filters.primaryAgents.has(er._primary_agent)) continue;
      if (filters.archived === "only"    && !er._is_archived) continue;
      if (filters.archived === "exclude" &&  er._is_archived) continue;
      if (filters.active90 === "only"    && !er._is_active_90d) continue;
      if (filters.active90 === "exclude" &&  er._is_active_90d) continue;
      // Generic eco column filters
      let pass = true;
      for (const [col, vals] of Object.entries(filters.eco)) {
        if (!vals || vals.length === 0) continue;
        const v = er[col];
        if (v != null && v !== "" && !vals.includes(String(v))) { pass = false; break; }
      }
      if (!pass) continue;
      // Reset or redefine adoption semantics per the depth filter. These fields
      // are mutated per render pass; always reset so a prior render's state
      // doesn't leak into this one.
      if (depthLevels) {
        er._adopted = depthLevels.has(er._level);
        er._lbl = er._adopted ? "agentic" : "none";
      } else {
        er._adopted = er._adopted_orig;
        er._lbl = er._lbl_orig;
      }
      // Hide-Claude toggle — rewrite agent fields and flip Claude-only repos to non-adopted.
      if (filters.hideClaude) {
        er._agents  = er._non_claude_agents;
        er._current = er._current_orig.filter(a => !isClaudeAgent(a));
        er._configured = er._configured_orig.filter(a => !isClaudeAgent(a));
        if (isClaudeAgent(er._primary_agent_orig)) {
          er._primary_agent = er._non_claude_agents[0] || "";
        } else {
          er._primary_agent = er._primary_agent_orig;
        }
        if (!er._has_non_claude) {
          er._adopted = false;
          er._lbl = "none";
          er._level = "none";
        } else {
          er._level = er._level_orig;
        }
      } else {
        er._agents = er._agents_orig;
        er._current = er._current_orig;
        er._configured = er._configured_orig;
        er._primary_agent = er._primary_agent_orig;
        er._level = er._level_orig;
      }
      rows.push(er);
    }
  }
  _filteredRowsCache.set(cacheKey, rows);
  return rows;
}

function getStackRows(stackLabel) {
  return getFilteredRows([stackLabel]);
}

// ── Chart infrastructure ───────────────────────────────────────────────────────
function getTheme() {
  const s = getComputedStyle(document.documentElement);
  return {
    text:   s.getPropertyValue("--gc-text").trim()   || "#201d16",
    grid:   s.getPropertyValue("--gc-border").trim() || "#e2dbc6",
    muted:  s.getPropertyValue("--gc-muted").trim()  || "#6d6554",
    surface:s.getPropertyValue("--gc-surface").trim()|| "#fffdf8",
  };
}
function destroyChart(id) {
  if (charts[id]) { charts[id].destroy(); delete charts[id]; }
}
function destroyPrefix(prefix) {
  Object.keys(charts).filter(k => k.startsWith(prefix)).forEach(k => { charts[k].destroy(); delete charts[k]; });
}
function mkChart(id, type, data, options, plugins) {
  // Fast-mode short-circuit: during PDF export we only need the 12 highlight
  // charts. Skipping all other mkChart calls cuts ~30 charts × ~50-150ms each.
  if (_exportFastMode && typeof EXPORT_HIGHLIGHT_IDS !== "undefined" && !EXPORT_HIGHLIGHT_IDS.has(id)) {
    return null;
  }
  const el = document.getElementById(id);
  if (!el) return null;
  // Clear any prior empty-state note and restore visibility.
  if (el.parentNode) {
    const note = el.parentNode.querySelector(`.compare-empty-note[data-for="${id}"]`);
    if (note) note.remove();
  }
  el.style.display = "";
  const existing = charts[id];
  // Recreate when inline plugins are requested — Chart.js binds them at construction.
  if (existing && existing.config && existing.config.type === type && !plugins) {
    existing.data = data;
    existing.options = options;
    existing.update("none");
    return existing;
  }
  if (existing) { existing.destroy(); delete charts[id]; }
  const c = new Chart(el.getContext("2d"), { type, data, options, plugins: plugins || [] });
  charts[id] = c;
  return c;
}

// Dashed vertical reference line plugin — reads x value + label from
// options.plugins.verticalRef = { value: <x>, label: "...", color: "..." }.
const verticalRefLinePlugin = {
  id: "verticalRefLine",
  afterDatasetsDraw(chart, _args, opts) {
    const cfg = chart.options.plugins && chart.options.plugins.verticalRef;
    if (!cfg || cfg.value == null) return;
    const xs = chart.scales.x;
    if (!xs) return;
    const x = xs.getPixelForValue(cfg.value);
    const { top, bottom } = chart.chartArea;
    const ctx = chart.ctx;
    ctx.save();
    ctx.strokeStyle = cfg.color || "#E53935";
    ctx.lineWidth = 1.5;
    ctx.setLineDash([6, 4]);
    ctx.beginPath();
    ctx.moveTo(x, top);
    ctx.lineTo(x, bottom);
    ctx.stroke();
    if (cfg.label) {
      ctx.setLineDash([]);
      ctx.fillStyle = cfg.color || "#E53935";
      ctx.font = "11px sans-serif";
      ctx.textBaseline = "top";
      ctx.textAlign = "left";
      ctx.fillText(cfg.label, x + 4, top + 2);
    }
    ctx.restore();
  },
};

// ── PNG download per chart ─────────────────────────────────────────────────────
// Composes a presentation-ready PNG: brand header, chart body, footer with stacks + date.
// Cream background + navy accent matching the app brand ("gitcorpus.").
function _wrapTextCanvas(ctx, text, x, y, maxWidth, lineHeight, maxLines) {
  if (!text) return y;
  const words = String(text).split(/\s+/);
  let line = "";
  let lines = 0;
  for (let i = 0; i < words.length; i++) {
    const test = line + words[i] + " ";
    if (ctx.measureText(test).width > maxWidth && line) {
      ctx.fillText(line.trim(), x, y);
      line = words[i] + " ";
      y += lineHeight;
      lines++;
      if (maxLines && lines >= maxLines - 1) {
        // Final line with ellipsis if more words remain
        const rest = words.slice(i).join(" ");
        let truncated = rest;
        while (ctx.measureText(truncated + "…").width > maxWidth && truncated.length) {
          truncated = truncated.slice(0, -1);
        }
        ctx.fillText(truncated.trim() + (truncated.length < rest.length ? "…" : ""), x, y);
        return y + lineHeight;
      }
    } else {
      line = test;
    }
  }
  if (line.trim()) ctx.fillText(line.trim(), x, y);
  return y + lineHeight;
}

// Resolve a human-readable chart title for a canvas. For slot-based grids
// (buildCompareSlots), the nearest card's h4 is the literal label "Stack" — we
// skip that and combine the outer section title with the selected stack value.
function resolveCanvasTitle(canvas, name) {
  const slot = canvas.closest(".compare-slot");
  if (slot) {
    const outerCard = slot.parentElement?.closest(".compare-chart-card");
    const outerHeading = outerCard?.querySelector("h3, h4");
    const sel = slot.querySelector(".compare-slot-select");
    const section = outerHeading ? outerHeading.textContent.trim() : "";
    const label = sel ? sel.value : (slot.querySelector(".compare-slot-header h4")?.textContent.trim() || "");
    const combined = section && label ? `${section} — ${label}` : (section || label || name || canvas.id);
    return combined.replace(/\s+/g, " ");
  }
  const card = canvas.closest(".compare-chart-card");
  const wrap = canvas.closest(".compare-chart-wrap");
  let heading = null;
  if (wrap) {
    let prev = wrap.previousElementSibling;
    while (prev && !/^H[1-6]$/.test(prev.tagName)) prev = prev.previousElementSibling;
    if (prev && card && card.contains(prev)) heading = prev;
  }
  if (!heading && card) heading = card.querySelector("h3, h4");
  return (heading ? heading.textContent : (name || canvas.id)).trim().replace(/\s+/g, " ");
}

function downloadCanvasPNG(canvas, name) {
  if (!canvas) return;
  try {
    const card = canvas.closest(".compare-chart-card");
    const title = resolveCanvasTitle(canvas, name);
    const info = (typeof infoEntryFor === "function" ? infoEntryFor(canvas.id) : null) || {};
    const subtitle = info.what || "";
    const stackList = (typeof stacks !== "undefined" && stacks.length)
      ? stacks.map(s => s.label).join(" · ") : "";
    const now = new Date();
    const dateStr = now.toLocaleDateString("en-US", { year: "numeric", month: "long", day: "numeric" });

    // Dimensions — proportional to source canvas density so retina charts stay crisp
    const srcW = canvas.width;
    const srcH = canvas.height;
    const scale = Math.max(1, Math.min(2.5, srcW / 1200));
    const padX = Math.round(48 * scale);
    const headerH = subtitle ? Math.round(170 * scale) : Math.round(130 * scale);
    const footerH = Math.round(70 * scale);
    const W = srcW + padX * 2;
    const H = srcH + headerH + footerH;

    const out = document.createElement("canvas");
    out.width = W; out.height = H;
    const ctx = out.getContext("2d");

    // Cream background
    ctx.fillStyle = "#fffdf8";
    ctx.fillRect(0, 0, W, H);

    // Top accent bar (navy)
    ctx.fillStyle = "#1d3557";
    ctx.fillRect(0, 0, W, Math.round(6 * scale));

    const fontStack = `-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif`;

    // Logo (top-left)
    ctx.fillStyle = "#1d3557";
    ctx.font = `700 ${Math.round(22 * scale)}px ${fontStack}`;
    ctx.textAlign = "left"; ctx.textBaseline = "top";
    ctx.fillText("gitcorpus.", padX, Math.round(26 * scale));

    // Date (top-right)
    ctx.fillStyle = "#6d6554";
    ctx.font = `400 ${Math.round(14 * scale)}px ${fontStack}`;
    ctx.textAlign = "right";
    ctx.fillText(dateStr, W - padX, Math.round(30 * scale));

    // Title
    ctx.textAlign = "left";
    ctx.fillStyle = "#201d16";
    ctx.font = `700 ${Math.round(28 * scale)}px ${fontStack}`;
    ctx.fillText(title, padX, Math.round(66 * scale));

    // Subtitle (what-line, max 2 lines)
    if (subtitle) {
      ctx.fillStyle = "#504936";
      ctx.font = `400 ${Math.round(16 * scale)}px ${fontStack}`;
      _wrapTextCanvas(ctx, subtitle, padX, Math.round(108 * scale), W - padX * 2, Math.round(22 * scale), 2);
    }

    // Chart body
    ctx.drawImage(canvas, padX, headerH);

    // Footer divider
    const footerTop = H - footerH;
    ctx.strokeStyle = "#e2dbc6";
    ctx.lineWidth = Math.max(1, Math.round(1 * scale));
    ctx.beginPath();
    ctx.moveTo(padX, footerTop + Math.round(10 * scale));
    ctx.lineTo(W - padX, footerTop + Math.round(10 * scale));
    ctx.stroke();

    // Footer — stacks (left)
    ctx.textBaseline = "top";
    ctx.textAlign = "left";
    ctx.fillStyle = "#6d6554";
    ctx.font = `400 ${Math.round(13 * scale)}px ${fontStack}`;
    if (stackList) ctx.fillText(`Stacks: ${stackList}`, padX, footerTop + Math.round(28 * scale));

    // Footer — brand (right)
    ctx.textAlign = "right";
    ctx.fillStyle = "#1d3557";
    ctx.font = `700 ${Math.round(13 * scale)}px ${fontStack}`;
    ctx.fillText("gitcorpus. · Cross-Stack AI Adoption", W - padX, footerTop + Math.round(28 * scale));

    const url = out.toDataURL("image/png");
    const a = document.createElement("a");
    a.href = url;
    const safe = String(title || canvas.id || "chart").replace(/[^a-zA-Z0-9._-]+/g, "_").slice(0, 80);
    a.download = `gitcorpus_${safe}.png`;
    document.body.appendChild(a); a.click(); a.remove();
  } catch (e) { console.warn("PNG download failed", e); }
}
function attachDownloadButtons() {
  document.querySelectorAll("canvas[id]").forEach(canvas => {
    if (canvas.dataset.downloadWired === "1") return;
    const card = canvas.closest(".compare-chart-card");
    if (!card) return;
    // Prefer the heading that directly precedes this canvas's wrap (sub-card h4 case).
    let heading = null;
    const wrap = canvas.closest(".compare-chart-wrap");
    if (wrap) {
      let prev = wrap.previousElementSibling;
      while (prev && !/^H[1-6]$/.test(prev.tagName)) prev = prev.previousElementSibling;
      if (prev && card.contains(prev)) heading = prev;
    }
    if (!heading) heading = card.querySelector("h3, h4");
    if (!heading) return;
    if (heading.querySelector(".compare-dl-btn")) {
      canvas.dataset.downloadWired = "1";
      return;
    }
    const btn = document.createElement("button");
    btn.className = "compare-dl-btn";
    btn.type = "button";
    btn.title = "Download PNG";
    btn.setAttribute("aria-label", "Download PNG");
    btn.innerHTML = '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M10 3v10m0 0l-3.5-3.5M10 13l3.5-3.5M4 15.5v1A1.5 1.5 0 0 0 5.5 18h9a1.5 1.5 0 0 0 1.5-1.5v-1"/></svg>';
    btn.addEventListener("click", ev => {
      ev.preventDefault(); ev.stopPropagation();
      // Resolve title at click time so slot stack-switches reflect in filename.
      downloadCanvasPNG(canvas, resolveCanvasTitle(canvas));
    });
    heading.appendChild(btn);
    canvas.dataset.downloadWired = "1";
  });
}

// ── Normalization controls (per-chart + section-level) ────────────────────────
// Single-canvas charts use `normalizeMode[canvasId]`.
// Grid charts built via buildCompareSlots share one toggle keyed by the parent
// container id (`sectionNormalizeMode[containerId]`), so one click flips all
// stacks in the grid together — the per-card toggle was misleading given the
// JS/TS vs Go/Rust corpus-size gap (users saw 1-of-3 cards normalized by default).
// A second toggle (`denominatorMode[containerId]`) lets opt-in grids switch
// between "% of stack" and "% of agentic subset" to factor out the baseline
// agentic-rate difference across stacks.
const normalizeMode = {};
const sectionNormalizeMode = {};
const denominatorMode = {};
const canvasDenominatorMode = {};

function _sectionContainerOf(canvasEl) {
  if (!canvasEl) return null;
  const slotsParent = canvasEl.closest(".compare-slots");
  if (!slotsParent) return null;
  const container = slotsParent.parentElement;
  return container && container.id ? container : null;
}

function isNormalized(id) {
  const el = document.getElementById(id);
  if (el) {
    const container = _sectionContainerOf(el);
    if (container && sectionNormalizeMode[container.id]) return true;
  }
  return !!normalizeMode[id];
}

function getDenominator(canvasId) {
  const el = document.getElementById(canvasId);
  if (!el) return "total";
  const container = _sectionContainerOf(el);
  if (container && denominatorMode[container.id]) return denominatorMode[container.id];
  if (canvasDenominatorMode[canvasId]) return canvasDenominatorMode[canvasId];
  return "total";
}

function markNormalizable(id, opts) {
  const el = document.getElementById(id);
  if (!el) return;
  el.dataset.normalizable = "1";
  if (opts && opts.denominator) el.dataset.denomToggle = "1";
}

function _mkToolbarBtn(spec) {
  const btn = document.createElement("button");
  btn.className = spec.className + (spec.active ? " active" : "");
  btn.type = "button";
  btn.title = spec.title;
  btn.setAttribute("aria-label", spec.label);
  btn.setAttribute("aria-pressed", spec.active ? "true" : "false");
  btn.textContent = spec.text;
  btn.addEventListener("click", ev => {
    ev.preventDefault(); ev.stopPropagation();
    spec.onClick();
  });
  return btn;
}

function attachNormalizeButtons() {
  const sections = new Map();
  const singletons = [];
  document.querySelectorAll('canvas[data-normalizable="1"]').forEach(canvas => {
    const container = _sectionContainerOf(canvas);
    if (container) {
      const key = container.id;
      if (!sections.has(key)) {
        const parentCard = container.closest(".compare-chart-card");
        const heading = parentCard ? parentCard.querySelector(":scope > h3, :scope > h4") : null;
        sections.set(key, { heading, canvases: [], denom: false });
      }
      const info = sections.get(key);
      info.canvases.push(canvas);
      if (canvas.dataset.denomToggle === "1") info.denom = true;
      return;
    }
    singletons.push(canvas);
  });

  sections.forEach((info, key) => {
    if (!info.heading) return;
    const active = !!sectionNormalizeMode[key];
    const normTitle = active ? "Showing % of base. Click to show raw counts." : "Show as % (flips every stack in this section together).";
    let normBtn = info.heading.querySelector(".compare-norm-btn");
    if (normBtn) {
      normBtn.classList.toggle("active", active);
      normBtn.setAttribute("aria-pressed", active ? "true" : "false");
      normBtn.title = normTitle;
    } else {
      normBtn = _mkToolbarBtn({
        className: "compare-norm-btn",
        text: "%",
        active,
        label: "Toggle normalize to percent (section-wide)",
        title: normTitle,
        onClick: () => { sectionNormalizeMode[key] = !sectionNormalizeMode[key]; renderActiveTab(); },
      });
      info.heading.appendChild(normBtn);
    }
    if (info.denom) {
      const denomActive = denominatorMode[key] === "agentic";
      const denomTxt = denomActive ? "base: agentic" : "base: stack";
      const denomTitle = denomActive
        ? "Denominator = agentic repos per stack. Click to switch to full stack base."
        : "Denominator = all repos per stack. Click to use the agentic subset instead (factors out the baseline agentic-rate gap).";
      let denomBtn = info.heading.querySelector(".compare-denom-btn");
      if (denomBtn) {
        denomBtn.classList.toggle("active", denomActive);
        denomBtn.setAttribute("aria-pressed", denomActive ? "true" : "false");
        denomBtn.title = denomTitle;
        denomBtn.textContent = denomTxt;
      } else {
        denomBtn = _mkToolbarBtn({
          className: "compare-denom-btn",
          text: denomTxt,
          active: denomActive,
          label: "Toggle denominator base (stack total vs agentic subset)",
          title: denomTitle,
          onClick: () => {
            denominatorMode[key] = denomActive ? "total" : "agentic";
            renderActiveTab();
          },
        });
        info.heading.appendChild(denomBtn);
      }
    }
  });

  singletons.forEach(canvas => {
    const card = canvas.closest(".compare-chart-card");
    if (!card) return;
    let heading = null;
    const wrap = canvas.closest(".compare-chart-wrap");
    if (wrap) {
      let prev = wrap.previousElementSibling;
      while (prev && !/^H[1-6]$/.test(prev.tagName)) prev = prev.previousElementSibling;
      if (prev && card.contains(prev)) heading = prev;
    }
    if (!heading) heading = card.querySelector("h3, h4");
    if (!heading) return;
    const active = isNormalized(canvas.id);
    let btn = heading.querySelector(".compare-norm-btn");
    if (btn) {
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
      btn.title = active ? "Show raw counts" : "Normalize to %";
      return;
    }
    btn = _mkToolbarBtn({
      className: "compare-norm-btn",
      text: "%",
      active,
      label: "Toggle normalize to percent",
      title: active ? "Show raw counts" : "Normalize to %",
      onClick: () => { normalizeMode[canvas.id] = !normalizeMode[canvas.id]; renderActiveTab(); },
    });
    heading.appendChild(btn);

    if (canvas.dataset.denomToggle === "1") {
      const denomActive = canvasDenominatorMode[canvas.id] === "agentic";
      const denomTxt = denomActive ? "base: agentic" : "base: stack";
      const denomTitle = denomActive
        ? "Denominator = agentic repos per stack. Click to switch to full stack base."
        : "Denominator = all repos per stack. Click to use the agentic subset instead (factors out the baseline agentic-rate gap).";
      let denomBtn = heading.querySelector(".compare-denom-btn");
      if (denomBtn) {
        denomBtn.classList.toggle("active", denomActive);
        denomBtn.setAttribute("aria-pressed", denomActive ? "true" : "false");
        denomBtn.title = denomTitle;
        denomBtn.textContent = denomTxt;
      } else {
        denomBtn = _mkToolbarBtn({
          className: "compare-denom-btn",
          text: denomTxt,
          active: denomActive,
          label: "Toggle denominator base (stack total vs agentic subset)",
          title: denomTitle,
          onClick: () => {
            canvasDenominatorMode[canvas.id] = denomActive ? "total" : "agentic";
            renderActiveTab();
          },
        });
        heading.appendChild(denomBtn);
      }
    }
  });
}

// ── Per-chart "info" popover ──────────────────────────────────────────────────
// Describes what the chart shows, the stacks compared, and one or two findings.
// Entry lookup: exact canvas id first; else the longest matching prefix.
const CHART_INFO = {
  // ── Overview ────────────────────────────────────────────────────────────
  "chart-adoption-bars": {
    title: "Adoption Rate by Stack",
    what: "The percentage of repos in each language where we found AI coding tools being used.",
    howTo: "Taller bar = more repos use AI in that language. The thin line on top shows how sure we are of the number — a short line means we're very confident.",
    why: "A one-glance picture of which languages have the most AI adoption today.",
  },
  "chart-adoption-depth": {
    title: "Adoption Depth",
    what: "Of the repos that use AI, how much of their code is actually written by it.",
    howTo: "Each bar is split into three slices: a tiny bit of AI code (Limited), a noticeable share (Consistent), or most of it (Pervasive).",
    why: "Shows whether AI is just being tried out or deeply used in each stack.",
  },
  "chart-channel-breadth": {
    title: "Detection Signal Breadth",
    what: "Which types of evidence revealed AI usage in each stack — files on disk, commit messages, pull requests, author names, branch names.",
    howTo: "Taller bar = more repos showed that type of evidence. Compare which signals are strong versus weak per stack.",
    why: "AI leaves different footprints in different stacks. Shows where the proof of AI usage actually lives.",
  },
  "chart-agents-md-exclusion": {
    title: "AGENTS.md Exclusion Impact",
    what: "How much the current adoption rate would grow if repos whose ONLY AI signal is a shared AGENTS.md marker were counted in.",
    howTo: "Dark bar = adoption rate as reported. Light extension = extra repos added back if the AGENTS.md-only exclusion were lifted.",
    why: "AGENTS.md is a generic prompt file that can live in any repo without proof an agent was used. The chart shows how conservative the main rate is.",
  },
  "chart-intensity-distribution": {
    title: "Adoption Intensity Distribution",
    what: "Among AI-using repos in each stack, how much of their recent code is actually written by AI.",
    howTo: "Each bar shows a percentile range: thick = middle half of repos (P25–P75), thin whiskers = P10–P90. A high bar means AI writes a lot of the code.",
    why: "Separates stacks where AI is a light assistant from stacks where AI does most of the coding.",
  },
  // ── Agents ─────────────────────────────────────────────────────────────
  "compare-agent-lifecycle-stacks": {
    title: "Agent Lifecycle Funnel",
    what: "A funnel showing how repos move from 'tool installed' to 'AI really writing commits'.",
    howTo: "Each step is a drop-off. A big gap between two steps means repos get stuck at that stage.",
    why: "Reveals whether developers actually use the tools they install — or if configs just sit there unused.",
  },
  "chart-agent-concentration": {
    title: "Multi-Agent Concentration",
    what: "Among repos that use AI, how many stick to one tool versus mix several.",
    howTo: "Bars split into '1 agent', '2 agents', '3+'. A big '1 agent' slice means developers pick one tool and stay loyal to it.",
    why: "Shows whether the ecosystem rewards loyalty or a multi-tool workflow.",
  },
  "chart-primary-agent-combined": {
    title: "Primary Agent Market Share",
    what: "In each stack, which single AI tool is used most often per repo (its 'main' tool).",
    howTo: "Taller bar = more repos pick that tool as their main AI. Bars for different stacks sit side-by-side so you can compare.",
    why: "Who is winning the 'default AI tool' spot in each language community.",
  },
  "chart-agents-top-combined": {
    title: "Top Agents",
    what: "The most popular AI tools, counted across all stacks. One repo can use several at once.",
    howTo: "Each group of bars is one tool, with a bar per stack. Compare how the same tool performs in different languages.",
    why: "Spotlights which AI products have broad appeal versus niche ones.",
  },
  "compare-tool-loyalty-stacks": {
    title: "Tool Loyalty",
    what: "Of the AI-using repos in each stack, how many use just one tool ('loyal') versus several ('polyglot').",
    howTo: "Big loyal slice = developers pick one and stick. Big polyglot slice = they combine multiple tools.",
    why: "Tells you whether a stack has a clear winner or a competitive mix.",
  },
  "chart-agent-diversity": {
    title: "Agent Diversity",
    what: "How evenly AI tool usage is spread across many different agents in each stack.",
    howTo: "Taller bar = usage is spread across many tools (healthy variety). Shorter bar = one or two tools dominate everything.",
    why: "High diversity means developers have real choice; low means one tool is winning the whole stack.",
  },
  "chart-commit-depth": {
    title: "AI Commit Density",
    what: "A histogram showing how much of each repo's code is actually written by AI.",
    howTo: "X-axis = share of commits written by AI (0% to 100%). Taller bar on the right = more repos where AI does lots of work.",
    why: "The right-side mass is where AI is doing real coding work, not just helping.",
  },
  "compare-commit-density-hist-stacks": {
    title: "AI Density Distribution",
    what: "Same histogram as above, but shown separately per stack so you can compare how deep AI goes in each language.",
    howTo: "Peaks near 0% = AI is only set up, not used. Peaks near 100% = AI writes most of the code.",
    why: "Reveals whether a stack uses AI deeply or just dabbles.",
  },
  "chart-agent-families-treemap": {
    title: "Agent Families Treemap",
    what: "Every AI tool we recognized, drawn as rectangles.",
    howTo: "Bigger rectangle = more repos use that tool. Tile color = pricing category (Free / Pay-per-use / Subscription / Unknown).",
    why: "One picture that shows both which tools are popular AND whether they are free or paid.",
  },
  "chart-agent-debuts": {
    title: "Agent Debut Timeline",
    what: "For each top AI tool in each stack, when did it first show up — the earliest repo (P0) and the typical arrival time (median P50).",
    howTo: "Each horizontal bar spans from P0 (first-ever appearance) to P50 (half of its repos had adopted by this date). A short bar = adoption came in a sudden wave; a long bar = slow diffusion.",
    why: "Separates tools that spread like wildfire from ones that trickled in gradually.",
  },
  "chart-agent-pioneer-lag": {
    title: "Agent Pioneer Repo — Creation vs First Signal",
    what: "For each top agent in each stack, the one 'pioneer' repo with the earliest-ever first signal. Shows both its creation date (hollow dot) and its first-signal date (filled dot).",
    howTo: "A long line between the two dots = the agent arrived long after the repo was born (retrofit). A short line = agent arrived at or near repo birth (greenfield). Click a dumbbell to open the pioneer repo's details.",
    why: "Spots the 'patient zero' of each tool in each stack — useful for provenance questions and retrofit-vs-greenfield storytelling.",
  },
  "chart-adoption-per-agent": {
    title: "Adoption Depth per Agent",
    what: "For each popular AI tool, the share of its users who use it deeply (not just trying it out).",
    howTo: "Tall bar = this tool drives real coding work. Short bar = people install it but barely use it.",
    why: "Separates 'sticky' tools from 'curious glance' tools.",
  },
  "chart-paid-vs-free": {
    title: "Paid vs Free Tool Mix",
    what: "Of repos using AI, what share picked a free tool, a pay-per-use tool, or a paid subscription.",
    howTo: "Three colored slices per stack. Biggest slice = dominant pricing model in that language community.",
    why: "Shows whether the open-source world is sticking with free AI tools or moving toward paid ones.",
  },
  "chart-density-by-agent-combined": {
    title: "AI Density by Agent",
    what: "For each stack, how deep different AI tools get into actual code commits.",
    howTo: "Bars show the typical AI-code share per tool. A tall bar means this tool does real work; a short bar means it just assists.",
    why: "Separates tools that 'write code for you' from tools that just 'help you write'.",
  },
  // ── Geography ──────────────────────────────────────────────────────────
  "chart-world-map": {
    title: "World Map — Adoption Rate",
    what: "A world map colored by how much each country's repos use AI.",
    howTo: "Darker country = higher AI adoption rate. Grey countries don't have enough repos to measure reliably.",
    why: "Geography of AI adoption at a glance — which regions are leading or lagging.",
  },
  "chart-country-resolution-combined": {
    title: "Country Resolution per Stack",
    what: "How well we identified each repo's country from owner data.",
    howTo: "Big bars = we were able to pin down the country. Small bars = we couldn't tell where the repo is from.",
    why: "Tells you how reliable the geographic charts are for this stack before you trust them.",
  },
  "chart-country-transparency": {
    title: "Country Transparency per Stack",
    what: "Per country, what share of owners openly declared their location (strong signal) versus those only inferred weakly (e.g. from a blog TLD or timezone).",
    howTo: "Top of each bar = strong declarations (flag, country name, ISO code). Bottom = weaker inferences. Pick a stack from the dropdown to filter.",
    why: "High-transparency countries give more trustworthy adoption numbers; low-transparency ones warrant caution.",
  },
  "chart-country-top5-strong": {
    title: "Top 5 Countries — Strong Location Share",
    what: "The five countries where owners most openly declare their location (flag, country name, ISO code, or named city).",
    howTo: "Taller bar = higher share of declarations are 'strong' (vs. inferred). Pick a stack to see its leaderboard; 'All stacks' pools across the corpus.",
    why: "These countries deliver the cleanest geographic adoption signal. Perfect for anchoring country-level stories.",
  },
  "chart-world-regions": {
    title: "Adoption by World Region",
    what: "AI adoption rate per big world region (Europe, East Asia, etc.), averaged across all stacks.",
    howTo: "Taller bar = that region adopts AI more.",
    why: "Spots regional leaders and laggards in AI adoption.",
  },
  "compare-countries-stacks": {
    title: "Top Countries",
    what: "The countries with the most AI-using repos in each stack.",
    howTo: "Longest bar = country has the biggest number of AI repos in this stack.",
    why: "Reveals the 'where' behind each language's AI community.",
  },
  "chart-income-group": {
    title: "Adoption × Income Group",
    what: "AI adoption rate split by the income level of the owner's country (high / upper-middle / lower-middle / low).",
    howTo: "Taller bar = that income tier adopts AI more.",
    why: "Reveals whether AI tools are rich-country luxuries or more widely adopted.",
  },
  "compare-pricing-income-stacks": {
    title: "Pricing × Income",
    what: "In each stack: AI adoption rate per income group, plus the share using free versus paid tools.",
    howTo: "Compare bar heights across income tiers. Watch whether poorer-country developers lean toward free tools or skip AI altogether.",
    why: "Tells you if paywalls are shaping who gets to use AI.",
  },
  "compare-mena-countries-stacks": {
    title: "MENA Countries — Detail",
    what: "AI adoption rate in Middle East & North Africa countries for this stack.",
    howTo: "Taller bar = more AI-using repos in that country.",
    why: "Zooms in on a specific region's adoption pattern.",
  },
  "compare-country-heatmap": {
    title: "Country × Time — Sparklines",
    what: "For each top country, a mini line showing how AI adoption rose or fell over time.",
    howTo: "Line going up = that country is adopting AI faster recently. Flat = steady. Down = slowing.",
    why: "Spots which countries are picking up speed on AI adoption right now.",
  },
  "compare-country-bump-stacks": {
    title: "Country Adoption Trend — compare two picks",
    what: "Pick two stack + country combos and compare their adoption trends side by side.",
    howTo: "Two lines over time. A line pulling away = that country/stack is pulling ahead in AI adoption.",
    why: "Direct head-to-head comparison for cross-country or cross-stack stories.",
  },
  "chart-country-cumulative": {
    title: "Cumulative Agentic Repos per Country",
    what: "Running total of AI-using repos per country over time.",
    howTo: "Line climbing fast = that country is accelerating. Flat line = no growth.",
    why: "Shows who is catching up or falling behind on AI adoption.",
  },
  "compare-country-agent-matrix": {
    title: "Country × Primary Agent",
    what: "For each top country in this stack, which AI tools dominate.",
    howTo: "Each row is a country. Each colored slice is one AI tool. Wide slice = that tool is king in that country.",
    why: "AI tool preferences vary by geography — different tools win in different places.",
  },
  // ── Time Series ────────────────────────────────────────────────────────
  "chart-time-series": {
    title: "Adoption Rate Over Time",
    what: "For each stack, the monthly AI adoption rate — of repos born that month, how many ended up using AI.",
    howTo: "Line going up = more newly created repos adopt AI. Months with very few new repos are skipped.",
    why: "Shows whether AI adoption is speeding up in each language.",
  },
  "chart-agent-emergence": {
    title: "Agent Emergence Timeline",
    what: "Running total of repos per AI tool over time.",
    howTo: "A line climbing steeply = that tool is growing fast. Early-starting lines = the pioneers of AI tooling.",
    why: "A horse-race showing which AI tools built their user base first and which are catching up.",
  },
  "compare-recency-depth-stacks": {
    title: "Recency × Adoption Depth per Stack",
    what: "Groups repos by how recently AI landed in them, then shows the depth mix inside each group.",
    howTo: "Left = recent adopters, right = older. Colored slices show whether AI is shallow or deep in each group.",
    why: "Reveals whether deep AI use takes time to build up or shows up fast.",
  },
  "compare-stacked-area-stacks": {
    title: "Monthly New Repos by Adoption Label",
    what: "How many new repos appear each month in each stack, colored by depth of AI use.",
    howTo: "Stacked monthly bars. Compare the heights of each colored slice over time.",
    why: "The pulse of new repo creation plus where the growth is happening in AI depth.",
  },
  "chart-adoption-timing": {
    title: "Signal Recency per Stack",
    what: "In each stack, how long ago AI first showed up for most AI-using repos.",
    howTo: "Mass on the left = AI fired recently (active adoption). Mass on the right = older adoption that's stabilizing.",
    why: "Separates 'new wave' stacks from 'mature AI user' stacks.",
  },
  "compare-days-hist-stacks": {
    title: "Days Since First AI Signal",
    what: "For each stack, a smooth curve showing how long ago AI first appeared in its repos.",
    howTo: "Peaks are adoption waves — bumps on the curve mean lots of repos joined AI around the same time.",
    why: "Finds the 'viral moments' in each stack's AI story.",
  },
  "chart-monthly-new-adopters": {
    title: "Monthly New Adopters",
    what: "Count of new AI-adopting repos per month, stacked by stack.",
    howTo: "Taller stack in a month = more new AI users that month. Compare which stack dominated the flow each month.",
    why: "A direct view of monthly AI adoption momentum.",
  },
  "chart-cumulative-adopters": {
    title: "Cumulative Agentic Repos per Stack",
    what: "Running total of AI-using repos per stack over time.",
    howTo: "Steeper curve = that stack is accumulating AI users faster. Toggle % to compare growth shape.",
    why: "Shows the long-term trajectory of AI adoption per stack.",
  },
  "chart-adoption-momentum": {
    title: "Adoption Momentum",
    what: "Share of each stack's AI-using repos that first adopted AI within short time windows (last 30, 90, 180, 365 days).",
    howTo: "Steep left-to-right rise = the stack has a long AI history. Flat line = most of its AI adoption happened recently.",
    why: "Separates 'early movers' from 'latecomers' in AI adoption.",
  },
  "chart-age-delay-hist": {
    title: "Time from Repo Creation to First AI Signal",
    what: "For each stack's AI-using repos, how long after the repo was created on GitHub did AI first show up.",
    howTo: "Bars at '<1mo' = AI appeared right at repo birth. Bars at '3yr+' = AI was added years later.",
    why: "Reveals whether AI arrives early with new projects or gets retrofitted onto old ones.",
  },
  "chart-retrofit-greenfield": {
    title: "Greenfield vs Retrofit Adoption",
    what: "Same gap as above, but grouped: AI added right at repo birth (Greenfield) versus added long after (Retrofit).",
    howTo: "Big green slice = AI used from the start. Big grey/orange slice = AI bolted onto the project later.",
    why: "Shows the 'greenfield vs legacy' story — is AI a fresh-start thing or a late addition?",
  },
  "chart-authored-depth": {
    title: "AI-Authored Commit Depth per Stack",
    what: "For AI-using repos, how much of the recent code is actually written by AI.",
    howTo: "Each stack is one 100% stacked bar, colored from 'AI only configured' to 'AI writes 80%+ of commits'.",
    why: "Separates 'tool is in the config' from 'AI is really doing the coding'.",
  },
  "chart-top-countries-timeline": {
    title: "Top Adopted Countries Over Time",
    what: "Running total of AI-using repos per top country over time.",
    howTo: "Fast-climbing line = that country is accelerating. Flat line = steady or stalled.",
    why: "A race chart showing which countries are picking up AI adoption fastest.",
  },
  "chart-top-countries-monthly": {
    title: "Top Countries — Monthly New Agentic Repos",
    what: "Monthly inflow of new AI-using repos per top country.",
    howTo: "Peaks = months where lots of new repos from that country adopted AI.",
    why: "Spots acceleration events or news-driven adoption spikes.",
  },
  "chart-creation-cohorts": {
    title: "Adoption by Creation Cohort",
    what: "Groups repos by the quarter they were first created on GitHub, then shows what share of each quarter's repos ended up using AI.",
    howTo: "Each bar is one creation quarter. Taller bar = that cohort adopted AI more. Quarters with fewer than 20 repos per stack are skipped.",
    why: "Separates 'born agentic' repos (recent quarters) from older ones retrofitted with AI later.",
  },
  // ── Size ───────────────────────────────────────────────────────────────
  "chart-size-tertile": {
    title: "Adoption Rate by Stars Tertile",
    what: "Repos in each stack split into three groups by popularity (stars): Small / Medium / Large. Shows AI adoption rate per group.",
    howTo: "Rising bars left-to-right = bigger (more popular) repos adopt AI more.",
    why: "Shows whether AI is for small hobby repos or serious popular projects.",
  },
  "chart-size-commits-tertile": {
    title: "Adoption Rate by Commits Tertile",
    what: "Same idea as above but grouped by how active the repo is (commit count), not how popular.",
    howTo: "Rising bars left-to-right = more active repos adopt AI more.",
    why: "Separates dead repos from active ones and shows which adopt AI more.",
  },
  "chart-size-stars": {
    title: "Median Stars by Adoption Category",
    what: "Typical (middle) star count for AI-using repos versus non-AI repos.",
    howTo: "Taller bar on 'Agentic' = AI-using repos tend to be more popular than non-AI repos.",
    why: "Does AI adoption go with fame or obscurity?",
  },
  "chart-size-commits": {
    title: "Median Commits by Adoption Category",
    what: "Typical commit count for AI versus non-AI repos.",
    howTo: "Taller bar on 'Agentic' = AI-using repos are more actively developed.",
    why: "Shows whether AI tools correlate with active projects or sit on dead ones.",
  },
  // ── Depth & Ecosystems ─────────────────────────────────────────────────
  "chart-semantics-coverage": {
    title: "Evidence Semantics Coverage",
    what: "What types of AI evidence we found in each stack — config files, activity logs, authorship, old traces, generated code.",
    howTo: "Taller slice = we found more of that type of evidence in that stack.",
    why: "Reveals the 'shape' of AI fingerprinting in each stack — some leave config trails, others leave commit trails.",
  },
  "chart-history-coverage": {
    title: "History Scan Quality",
    what: "How much of each repo's history we were able to scan for AI evidence.",
    howTo: "Mass on the right = we scanned most of the repo's history. Mass on the left = we only saw a slice.",
    why: "Tells you how trustworthy the AI-detection signal is per repo.",
  },
  "compare-ecosystem-stacks": {
    title: "Adoption Rate by Framework",
    what: "AI adoption rate per framework hint (Django, Spring, React, etc.).",
    howTo: "Taller bar = repos using that framework adopt AI more. Frameworks with fewer than 5 repos are hidden.",
    why: "Shows whether AI adoption depends on which framework a repo uses.",
  },
  "compare-framework-dotplot-stacks": {
    title: "Framework Adoption vs Sample Size",
    what: "Same adoption-by-framework story, but each framework is a dot whose size shows how many repos it represents. JS/TS only.",
    howTo: "X-axis = adoption rate. Bigger dot = more repos, so more trustworthy. The dashed line is the stack's overall adoption rate — dots to the right of it beat the average.",
    why: "Keeps sample-size weight visible so you don't overweight a 5-repo framework that happens to show 100% adoption.",
  },
  "chart-license-adoption": {
    title: "Adoption Rate by License",
    what: "AI adoption rate split by what open-source license the repo uses (MIT, Apache-2.0, Copyleft, etc.).",
    howTo: "Taller bar = that license community adopts AI more. Bars hidden when fewer than 30 repos per stack × license.",
    why: "Tells you whether permissive-licence repos lean into AI more than copyleft ones, or whether license has no effect.",
  },
  "chart-agent-market-share": {
    title: "Agent Market Share Over Time",
    what: "Monthly share of AI-using repos per top tool — the market 'pie' changing over time.",
    howTo: "Thick colored band = that tool's dominant month. Thin band = losing market share.",
    why: "A moving picture of which AI tools are winning or fading month by month.",
  },
  "compare-cooccurrence-table": {
    title: "Tool Co-occurrence Heatmap",
    what: "Shows which AI tools get used together in the same repo.",
    howTo: "Pick a row and read across. The colored cell says what % of repos with the row tool ALSO have the column tool.",
    why: "Reveals natural tool combos — which agents pair up versus which are 'either/or'.",
  },
  "chart-jsts-ecosystem": {
    title: "Adoption Rate by Package Manager",
    what: "JS/TS repos grouped by package manager (npm, pnpm, yarn, bun, deno, vanilla).",
    howTo: "Taller bar = that package-manager community adopts AI more.",
    why: "Reveals whether modern tooling (pnpm, bun) correlates with AI adoption.",
  },
  "chart-jsts-language": {
    title: "Adoption Rate by Primary Language",
    what: "JS/TS repos split by whether they primarily use JavaScript or TypeScript.",
    howTo: "Taller bar = that language adopts AI more.",
    why: "Does the TypeScript community lean more into AI than JavaScript, or the opposite?",
  },
  "chart-jsts-size-stratum": {
    title: "Adoption Rate by Seed Size Stratum",
    what: "JS/TS repos split into small / medium / large (by stars and commits combined).",
    howTo: "Rising left-to-right = bigger repos adopt AI more.",
    why: "Same size-vs-adoption story as the main size chart but with JS/TS-specific grouping.",
  },
  "compare-jsts-lang-eco-heatmap": {
    title: "Language × Package Manager Heatmap",
    what: "For JS/TS: AI adoption rate for each combination of language (JS or TS) and package manager (npm, pnpm, etc.).",
    howTo: "Darker cell = higher AI adoption. Dashed cells = too few repos to trust.",
    why: "Spots the 'sweet spots' where certain language + tool combos have the highest AI usage.",
  },
};

function infoEntryFor(canvasId) {
  if (CHART_INFO[canvasId]) return CHART_INFO[canvasId];
  // Prefix match for slot ids like "compare-stacked-area-stacks-a"
  let best = null;
  Object.keys(CHART_INFO).forEach(k => {
    if (canvasId.startsWith(k + "-") && (!best || k.length > best.length)) best = k;
  });
  return best ? CHART_INFO[best] : null;
}

function slotLabelForBodyId(bodyId) {
  // bodyId like "compare-foo-a" — walk up to find the compare-slot card, then its <select>.
  const el = document.getElementById(bodyId);
  if (!el) return null;
  const card = el.closest(".compare-slot");
  if (!card) return null;
  const sel = card.querySelector(".compare-slot-select");
  return sel ? sel.value : null;
}

function computeChartFindings(canvasId) {
  const c = charts[canvasId];
  if (!c) return [];
  const ds = c.data && c.data.datasets || [];
  const labels = (c.data && c.data.labels) || [];
  if (!ds.length) return [];
  const findings = [];
  const fmt = v => Math.abs(v) >= 1 ? v.toLocaleString(undefined, { maximumFractionDigits: 1 }) : v.toFixed(2);

  if (ds.length === 1) {
    const d = ds[0];
    const vals = (d._raw || d.data).map(v => (v == null || isNaN(v)) ? null : +v);
    const nonNull = vals.map((v, i) => [v, i]).filter(([v]) => v != null);
    if (nonNull.length) {
      const maxP = nonNull.reduce((a, b) => b[0] > a[0] ? b : a);
      const total = nonNull.reduce((s, [v]) => s + v, 0);
      findings.push(`Peak: ${fmt(maxP[0])} at ${labels[maxP[1]] || "—"}`);
      if (total && total !== maxP[0]) findings.push(`Total across bins: ${fmt(total)}`);
    }
  } else {
    // Multi-series: show leader + runner-up by total
    const totals = ds.map(d => {
      const vals = (d._raw || d.data).map(v => (v == null || isNaN(v)) ? 0 : +v);
      return vals.reduce((s, v) => s + v, 0);
    });
    const ranked = ds.map((d, i) => ({ label: d.label || `Series ${i + 1}`, total: totals[i] }))
      .sort((a, b) => b.total - a.total);
    if (ranked[0]) findings.push(`Leader: ${ranked[0].label} (${fmt(ranked[0].total)})`);
    if (ranked[1]) findings.push(`Runner-up: ${ranked[1].label} (${fmt(ranked[1].total)})`);
  }
  return findings;
}

function stacksForChart(canvasId) {
  // Slot chart? Return the slot's selected stack.
  const slot = slotLabelForBodyId(canvasId);
  if (slot) return [slot];
  // Otherwise derive from dataset labels (combined chart).
  const c = charts[canvasId];
  if (!c) return [];
  const labels = (c.data && c.data.datasets || []).map(d => d.label).filter(Boolean);
  return [...new Set(labels)];
}

let _activeInfoPop = null;
let _activeInfoBackdrop = null;
function closeInfoPop() {
  if (_activeInfoPop) {
    _activeInfoPop.remove();
    _activeInfoPop = null;
  }
  if (_activeInfoBackdrop) {
    _activeInfoBackdrop.remove();
    _activeInfoBackdrop = null;
  }
  document.removeEventListener("keydown", _infoDocKey, true);
}
function _infoDocKey(ev) { if (ev.key === "Escape") closeInfoPop(); }

function openInfoPop(canvasId, anchorBtn) {
  closeInfoPop();
  const entry = infoEntryFor(canvasId);
  if (!entry) return;
  const stacks = stacksForChart(canvasId);
  const findings = computeChartFindings(canvasId);
  const backdrop = document.createElement("div");
  backdrop.className = "compare-info-backdrop";
  const pop = document.createElement("div");
  pop.className = "compare-info-pop";
  pop.setAttribute("role", "dialog");
  pop.setAttribute("aria-modal", "true");
  const stackHTML = stacks.length
    ? `<div class="compare-info-pop-stacks">${stacks.map(s => `<span class="compare-info-stack">${escapeHtml(s)}</span>`).join("")}</div>`
    : "";
  const findingsHTML = findings.length
    ? `<div class="compare-info-pop-findings"><h6>Key findings</h6><ul>${findings.map(f => `<li>${escapeHtml(f)}</li>`).join("")}</ul></div>`
    : "";
  const section = (label, body) => body
    ? `<div class="compare-info-pop-row"><span class="compare-info-pop-label">${escapeHtml(label)}</span><span class="compare-info-pop-body">${escapeHtml(body)}</span></div>`
    : "";
  const descHTML = entry.desc
    ? `<p class="compare-info-pop-desc">${escapeHtml(entry.desc)}</p>`
    : "";
  pop.innerHTML = `
    <div class="compare-info-pop-header">
      <h5>${escapeHtml(entry.title)}</h5>
      <button class="compare-info-pop-close" type="button" aria-label="Close">&times;</button>
    </div>
    <div class="compare-info-pop-content">
      ${section("What it shows", entry.what)}
      ${section("How to read it", entry.howTo)}
      ${section("Why it matters", entry.why)}
      ${descHTML}
      ${stackHTML}
      ${findingsHTML}
    </div>
  `;
  document.body.appendChild(backdrop);
  document.body.appendChild(pop);
  _activeInfoPop = pop;
  _activeInfoBackdrop = backdrop;
  pop.querySelector(".compare-info-pop-close").addEventListener("click", closeInfoPop);
  backdrop.addEventListener("click", closeInfoPop);
  setTimeout(() => {
    document.addEventListener("keydown", _infoDocKey, true);
  }, 0);
}

function escapeHtml(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

// ── 3D toggle registry ──────────────────────────────────────────────────────
// Lets specific 2D Chart.js charts expose a "3D" pill that swaps the canvas
// for a Plotly 3D rendering in-place, with a chart-local loader.
const _3D_RENDERERS = {}; // canvasId -> async function(hostDiv, chartJsInstance)
const _3D_STATE     = {}; // canvasId -> { active: bool, hostDiv, rendered: bool }

function register3DRenderer(canvasId, fn) { _3D_RENDERERS[canvasId] = fn; }

function attach3DToggleButtons() {
  Object.keys(_3D_RENDERERS).forEach(canvasId => {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return;
    const card = canvas.closest(".compare-chart-card");
    if (!card) return;
    const heading = card.querySelector("h3, h4");
    if (!heading) return;
    if (heading.querySelector(".compare-3d-btn")) return;
    const btn = document.createElement("button");
    btn.className = "compare-3d-btn";
    btn.type = "button";
    btn.title = "Toggle 3D view";
    btn.setAttribute("aria-label", "Toggle 3D view");
    btn.textContent = "3D";
    btn.dataset.canvasId = canvasId;
    btn.addEventListener("click", ev => {
      ev.preventDefault(); ev.stopPropagation();
      toggle3D(canvasId, btn);
    });
    heading.appendChild(btn);
  });
}

function toggle3D(canvasId, btn) {
  const canvas = document.getElementById(canvasId);
  if (!canvas) return;
  const wrap = canvas.closest(".compare-chart-wrap");
  if (!wrap) return;
  const state = _3D_STATE[canvasId] || (_3D_STATE[canvasId] = { active: false, rendered: false });

  if (state.active) {
    // Back to 2D: hide plotly, show canvas.
    if (state.hostDiv) state.hostDiv.style.display = "none";
    canvas.style.display = "";
    btn.classList.remove("active");
    btn.textContent = "3D";
    state.active = false;
    return;
  }

  // Switching to 3D: show chart-local spinner, then render.
  const loader = document.createElement("div");
  loader.className = "compare-3d-loader";
  loader.textContent = "Rendering 3D…";
  wrap.appendChild(loader);
  canvas.style.display = "none";
  btn.classList.add("active");
  btn.textContent = "2D";
  state.active = true;

  requestAnimationFrame(() => requestAnimationFrame(async () => {
    try {
      if (!state.hostDiv) {
        state.hostDiv = document.createElement("div");
        state.hostDiv.className = "compare-chart-3d-host";
        state.hostDiv.id = canvasId + "-3d";
        wrap.appendChild(state.hostDiv);
      }
      state.hostDiv.style.display = "";
      if (!state.rendered) {
        const chartJs = charts[canvasId];
        await _3D_RENDERERS[canvasId](state.hostDiv, chartJs);
        state.rendered = true;
      } else if (typeof state.resize === "function") {
        state.resize();
      } else if (typeof Plotly !== "undefined" && state.hostDiv && state.hostDiv._plotly) {
        Plotly.Plots.resize(state.hostDiv);
      }
    } catch (e) {
      console.error("3D render failed:", e);
      state.hostDiv && (state.hostDiv.innerHTML = `<div class="muted" style="padding:1rem;text-align:center">3D render failed: ${_escHtml(String(e.message || e))}</div>`);
    } finally {
      loader.remove();
    }
  }));
}

// Build 12 mesh3d triangles for a rectangular prism (bar) centered at (cx, cy)
// with half-width hw, going from z=0 to z=h.
function _bar3dPrism(cx, cy, h, hw, color) {
  const x = [cx-hw, cx+hw, cx+hw, cx-hw, cx-hw, cx+hw, cx+hw, cx-hw];
  const y = [cy-hw, cy-hw, cy+hw, cy+hw, cy-hw, cy-hw, cy+hw, cy+hw];
  const z = [0, 0, 0, 0, h, h, h, h];
  // 6 faces × 2 triangles each = 12 triangles
  const i = [0,0,  4,4,  0,0,  1,1,  2,2,  3,3];
  const j = [1,2,  6,7,  1,5,  2,6,  3,7,  0,4];
  const k = [2,3,  5,6,  5,4,  6,5,  7,6,  4,7];
  return { type: "mesh3d", x, y, z, i, j, k, color, opacity: 0.92, flatshading: true, hoverinfo: "skip" };
}

async function render3DIncomeByStack(host, chartJsInstance) {
  if (typeof Plotly === "undefined") throw new Error("Plotly not loaded");
  if (!chartJsInstance) throw new Error("source chart missing");
  const labels   = chartJsInstance.data.labels || [];          // income tiers
  const datasets = chartJsInstance.data.datasets || [];        // one per stack
  const stacks   = datasets.map(d => d.label || "");
  const th = getTheme();
  const dark = (document.documentElement.getAttribute("data-theme") || "").toLowerCase() === "dark";
  const paper = dark ? "#1a1a1a" : "#fffdf8";
  const grid  = dark ? "#333"    : "#d8d4c7";

  const hw = 0.33;
  const traces = [];
  // Also a scatter3d layer to carry per-bar hover info (anchor at bar top).
  const hoverX = [], hoverY = [], hoverZ = [], hoverText = [];

  datasets.forEach((d, iy) => {
    const color = typeof d.backgroundColor === "string" ? d.backgroundColor.replace(/cc$/i, "") : "#1565C0";
    (d.data || []).forEach((v, ix) => {
      if (v == null) return;
      const n = (d._n && d._n[ix]) || 0;
      traces.push(_bar3dPrism(ix, iy, v, hw, color));
      hoverX.push(ix); hoverY.push(iy); hoverZ.push(v);
      hoverText.push(`<b>${d.label}</b><br>${labels[ix]}<br>Adoption: ${v.toFixed(1)}%<br>n=${n.toLocaleString()}`);
    });
  });
  if (hoverX.length) {
    traces.push({
      type: "scatter3d", mode: "markers",
      x: hoverX, y: hoverY, z: hoverZ,
      marker: { size: 6, color: "rgba(0,0,0,0)" },
      text: hoverText, hovertemplate: "%{text}<extra></extra>",
      showlegend: false,
    });
  }

  const layout = {
    paper_bgcolor: paper,
    plot_bgcolor:  paper,
    margin: { l: 0, r: 0, b: 0, t: 10 },
    font: { color: th.text, size: 11 },
    showlegend: false,
    scene: {
      xaxis: { title: { text: "Income tier" }, tickmode: "array", tickvals: labels.map((_, i) => i), ticktext: labels, gridcolor: grid, color: th.text, range: [-0.6, labels.length - 0.4] },
      yaxis: { title: { text: "Stack" },        tickmode: "array", tickvals: stacks.map((_, i) => i), ticktext: stacks,  gridcolor: grid, color: th.text, range: [-0.6, stacks.length - 0.4] },
      zaxis: { title: { text: "Adoption rate (%)" }, gridcolor: grid, color: th.text, range: [0, 100] },
      camera: { eye: { x: 1.9, y: -1.7, z: 1.1 } },
      aspectratio: { x: 1.0, y: 1.0, z: 0.9 },
    },
  };
  await Plotly.newPlot(host, traces, layout, { displaylogo: false, responsive: true, modeBarButtonsToRemove: ["pan3d", "resetCameraLastSave3d"] });
  host._plotly = true;
  const st = _3D_STATE["chart-income-group"];
  if (st) st.resize = () => Plotly.Plots.resize(host);
}

register3DRenderer("chart-income-group", render3DIncomeByStack);

// ── 3D pioneer dumbbells (ECharts + echarts-gl) ────────────────────────────
// X=time (creation → first signal), Y=agent, Z=stack.
// Each (stack, agent) → one line3D segment with hollow created endpoint and
// filled signal endpoint. Rendered with ECharts rather than Plotly: better
// categorical 3D axes and less distortion on dumbbell shapes.
async function render3DAgentPioneerLag(host, chartJsInstance) {
  if (typeof echarts === "undefined") throw new Error("ECharts not loaded");
  if (!chartJsInstance) throw new Error("source chart missing");
  const datasets = chartJsInstance.data.datasets || [];
  if (!datasets.length) throw new Error("no pioneer data");

  const th = getTheme();
  const dark = (document.documentElement.getAttribute("data-theme") || "").toLowerCase() === "dark";
  const paper = dark ? "#1a1a1a" : "#fffdf8";
  const grid  = dark ? "#333"    : "#d8d4c7";

  // Collect unique agents (Y) and stacks (Z) preserving the Chart.js order.
  const yLabels = chartJsInstance.data?.labels ||
                  chartJsInstance.options?.scales?.y?.labels || [];
  const agents = Array.from(new Set(datasets.map(d => d._agent))).filter(Boolean);
  const agentOrder = yLabels.length ? yLabels.filter(a => agents.includes(a)) : agents;
  const stackOrder = [];
  datasets.forEach(d => { if (d._stack && !stackOrder.includes(d._stack)) stackOrder.push(d._stack); });

  // Build endpoint scatter pools + one line3D series per dumbbell.
  const createdPts = []; // [tCreated, agentIdx, stackIdx, meta…]
  const signalPts  = [];
  const lineSeries = [];
  datasets.forEach(d => {
    const m = d._meta; if (!m) return;
    const ai = agentOrder.indexOf(d._agent);
    const si = stackOrder.indexOf(d._stack);
    if (ai < 0 || si < 0) return;
    const color = (typeof d.borderColor === "string") ? d.borderColor : "#1565C0";
    createdPts.push({ value: [m.createdMs, ai, si], _color: color,
                      _stack: d._stack, _agent: d._agent, _meta: m, _which: "created" });
    signalPts.push({ value: [m.signalMs, ai, si], _color: color,
                     _stack: d._stack, _agent: d._agent, _meta: m, _which: "signal" });
    lineSeries.push({
      type: "line3D",
      coordinateSystem: "cartesian3D",
      data: [[m.createdMs, ai, si], [m.signalMs, ai, si]],
      lineStyle: { color, width: 4, opacity: 0.9 },
      silent: true,
    });
  });

  // Hollow created-markers + filled signal-markers (tooltip-enabled).
  const hoverFmt = (p) => {
    const m = p.data && p.data._meta;
    if (!m) return "";
    const which = p.data._which === "created" ? "◯ repo created" : "● first signal";
    return [
      `<b>${p.data._stack} — ${p.data._agent}</b>  (${which})`,
      `Pioneer: ${m.fullName || "(unknown)"}`,
      `Repo created: ${_fmtDateShort(m.createdMs)}`,
      `First signal: ${_fmtDateShort(m.signalMs)}`,
      `Gap: ${m.gapDays.toLocaleString()} days`,
    ].join("<br>");
  };

  const scatterCreated = {
    type: "scatter3D",
    coordinateSystem: "cartesian3D",
    data: createdPts,
    symbolSize: 10,
    itemStyle: {
      color: (params) => paper,
      borderColor: (params) => params.data._color,
      borderWidth: 2,
      opacity: 1,
    },
  };
  const scatterSignal = {
    type: "scatter3D",
    coordinateSystem: "cartesian3D",
    data: signalPts,
    symbolSize: 12,
    itemStyle: {
      color: (params) => params.data._color,
      opacity: 1,
    },
  };

  const allTimes = createdPts.concat(signalPts).map(p => p.value[0]);
  const xmin = Math.min(...allTimes), xmax = Math.max(...allTimes);
  const pad = Math.max((xmax - xmin) * 0.05, 1000 * 60 * 60 * 24 * 30);

  const option = {
    backgroundColor: paper,
    textStyle: { color: th.text },
    tooltip: {
      show: true,
      backgroundColor: dark ? "#111" : "#fff",
      borderColor: grid,
      textStyle: { color: th.text, fontSize: 12 },
      formatter: hoverFmt,
    },
    xAxis3D: {
      type: "value",
      min: xmin - pad,
      max: xmax + pad,
      name: "Time",
      nameTextStyle: { color: th.text },
      axisLabel: { color: th.text, formatter: (v) => _fmtDateShort(v).slice(0, 7) },
      axisLine:  { lineStyle: { color: grid } },
      splitLine: { lineStyle: { color: grid } },
    },
    yAxis3D: {
      type: "category",
      data: agentOrder,
      name: "Agent",
      nameTextStyle: { color: th.text },
      axisLabel: { color: th.text },
      axisLine:  { lineStyle: { color: grid } },
      splitLine: { lineStyle: { color: grid } },
    },
    zAxis3D: {
      type: "category",
      data: stackOrder,
      name: "Stack",
      nameTextStyle: { color: th.text },
      axisLabel: { color: th.text },
      axisLine:  { lineStyle: { color: grid } },
      splitLine: { lineStyle: { color: grid } },
    },
    grid3D: {
      boxWidth: 140,
      boxDepth: 80,
      boxHeight: 80,
      viewControl: {
        projection: "perspective",
        alpha: 18,
        beta: 40,
        distance: 220,
        autoRotate: false,
      },
      light: {
        main: { intensity: 1.0, shadow: false },
        ambient: { intensity: 0.5 },
      },
      environment: paper,
      axisPointer: { lineStyle: { color: grid } },
    },
    series: [...lineSeries, scatterCreated, scatterSignal],
  };

  host.style.minHeight = "520px";
  const inst = echarts.init(host, dark ? "dark" : null, { renderer: "canvas" });
  inst.setOption(option);
  host._echarts = inst;
  const st = _3D_STATE["chart-agent-pioneer-lag"];
  if (st) st.resize = () => inst.resize();
}

register3DRenderer("chart-agent-pioneer-lag", render3DAgentPioneerLag);

function attachInfoButtons() {
  document.querySelectorAll("canvas[id], .compare-slot-html[id], #compare-cooccurrence-table, #compare-country-heatmap, #compare-country-agent-matrix").forEach(el => {
    const canvasId = el.id;
    if (!canvasId) return;
    if (!infoEntryFor(canvasId)) return;
    const card = el.closest(".compare-chart-card");
    if (!card) return;
    let heading = null;
    const wrap = el.closest(".compare-chart-wrap");
    if (wrap) {
      let prev = wrap.previousElementSibling;
      while (prev && !/^H[1-6]$/.test(prev.tagName)) prev = prev.previousElementSibling;
      if (prev && card.contains(prev)) heading = prev;
    }
    if (!heading) heading = card.querySelector("h3, h4");
    if (!heading) return;
    if (heading.querySelector(".compare-info-btn")) return;
    const btn = document.createElement("button");
    btn.className = "compare-info-btn";
    btn.type = "button";
    btn.title = "What is this chart?";
    btn.setAttribute("aria-label", "Show chart info");
    btn.textContent = "i";
    btn.dataset.canvasId = canvasId;
    btn.addEventListener("click", ev => {
      ev.preventDefault(); ev.stopPropagation();
      if (_activeInfoPop && _activeInfoPop.dataset.for === canvasId) { closeInfoPop(); return; }
      openInfoPop(canvasId, btn);
      if (_activeInfoPop) _activeInfoPop.dataset.for = canvasId;
    });
    heading.appendChild(btn);
  });
}

function commonOpts(overrides) {
  const th = getTheme();
  return Object.assign({
    responsive: true,
    maintainAspectRatio: false,
    animation: false,
    onClick: (event, elements, chart) => {
      if (typeof _drillOnChartClick === "function") _drillOnChartClick(event, elements, chart);
    },
    plugins: {
      legend: { labels: { color: th.text, font: { size: 11 } } },
      tooltip: { mode: "index", intersect: false },
    },
    scales: {
      x: { ticks: { color: th.text }, grid: { color: th.grid } },
      y: { ticks: { color: th.text }, grid: { color: th.grid } },
    },
  }, overrides || {});
}

// Error-bar plugin (draws whiskers on bar charts where ds.errorBars is set)
const errorBarPlugin = {
  id: "errorBar",
  afterDatasetsDraw(chart) {
    const { ctx } = chart;
    chart.data.datasets.forEach((ds, di) => {
      if (!ds.errorBars) return;
      const meta = chart.getDatasetMeta(di);
      meta.data.forEach((bar, i) => {
        const ci = ds.errorBars[i];
        if (!ci) return;
        const isHoriz = chart.options.indexAxis === "y";
        ctx.save();
        ctx.strokeStyle = "#333";
        ctx.lineWidth = 1.5;
        if (isHoriz) {
          const y = bar.y, xLo = chart.scales.x.getPixelForValue(ci.lo * 100), xHi = chart.scales.x.getPixelForValue(ci.hi * 100);
          ctx.beginPath(); ctx.moveTo(xLo, y); ctx.lineTo(xHi, y); ctx.stroke();
          ctx.beginPath(); ctx.moveTo(xLo, y - 5); ctx.lineTo(xLo, y + 5); ctx.stroke();
          ctx.beginPath(); ctx.moveTo(xHi, y - 5); ctx.lineTo(xHi, y + 5); ctx.stroke();
        } else {
          const x = bar.x, yLo = chart.scales.y.getPixelForValue(ci.lo * 100), yHi = chart.scales.y.getPixelForValue(ci.hi * 100);
          ctx.beginPath(); ctx.moveTo(x, yLo); ctx.lineTo(x, yHi); ctx.stroke();
          ctx.beginPath(); ctx.moveTo(x - 5, yLo); ctx.lineTo(x + 5, yLo); ctx.stroke();
          ctx.beginPath(); ctx.moveTo(x - 5, yHi); ctx.lineTo(x + 5, yHi); ctx.stroke();
        }
        ctx.restore();
      });
    });
  },
};
Chart.register(errorBarPlugin);

// ── Per-stack grid helper ──────────────────────────────────────────────────────
const slotState = {};  // keyed by containerId → { a: label, b: label }

function buildCompareSlots(containerId, stackLabels, buildFn, opts) {
  if (_exportFastMode) return;
  opts = opts || {};
  const useHtml = opts.html === true;
  const tall = opts.tall === true;
  const container = document.getElementById(containerId);
  if (!container) return;
  destroyPrefix(containerId + "-");
  container.innerHTML = "";
  if (!stackLabels.length) return;
  const state = slotState[containerId] || {};
  if (!stackLabels.includes(state.a)) state.a = stackLabels[0];
  if (!stackLabels.includes(state.b)) state.b = stackLabels.length >= 2 ? stackLabels[1] : stackLabels[0];
  slotState[containerId] = state;
  const slots = document.createElement("div");
  slots.className = "compare-slots";
  container.appendChild(slots);
  const slotKeys = stackLabels.length >= 2 ? ["a", "b"] : ["a"];
  slotKeys.forEach(key => {
    const card = document.createElement("div");
    card.className = "compare-chart-card compare-slot" + (tall ? " compare-slot-tall" : "");
    const header = document.createElement("div");
    header.className = "compare-slot-header";
    const h4 = document.createElement("h4"); h4.textContent = opts.label || "Stack";
    const sel = document.createElement("select");
    sel.className = "compare-slot-select";
    stackLabels.forEach(l => {
      const o = document.createElement("option");
      o.value = l; o.textContent = l;
      if (l === state[key]) o.selected = true;
      sel.appendChild(o);
    });
    header.appendChild(h4); header.appendChild(sel);
    const bodyId = containerId + "-" + key;
    card.appendChild(header);
    let body;
    if (useHtml) {
      body = document.createElement("div");
      body.className = "compare-slot-html";
      body.id = bodyId;
    } else {
      body = document.createElement("div");
      body.className = "compare-chart-wrap";
      const canvas = document.createElement("canvas");
      canvas.id = bodyId;
      body.appendChild(canvas);
    }
    card.appendChild(body);
    slots.appendChild(card);
    const render = () => {
      destroyChart(bodyId);
      if (useHtml) document.getElementById(bodyId).innerHTML = "";
      buildFn(bodyId, state[key]);
    };
    sel.addEventListener("change", () => { state[key] = sel.value; render(); });
    render();
  });
}

function buildPerStackHtmlGrid(containerId, stackLabels, buildFn) {
  const container = document.getElementById(containerId);
  if (!container) return;
  container.innerHTML = "";
  if (!stackLabels.length) return;
  const grid = document.createElement("div");
  grid.className = "compare-per-stack-grid";
  container.appendChild(grid);
  stackLabels.forEach(label => {
    const card = document.createElement("div");
    card.className = "compare-chart-card";
    const h4 = document.createElement("h4"); h4.textContent = label; card.appendChild(h4);
    const inner = document.createElement("div");
    inner.id = containerId + "-" + label.replace(/[^a-zA-Z0-9]/g, "_");
    card.appendChild(inner);
    grid.appendChild(card);
    buildFn(inner.id, label);
  });
}

function buildPerStackGrid(containerId, stackLabels, buildFn) {
  const container = document.getElementById(containerId);
  if (!container) return;
  destroyPrefix(containerId + "-");
  container.innerHTML = "";
  if (!stackLabels.length) return;
  const grid = document.createElement("div");
  grid.className = "compare-per-stack-grid";
  container.appendChild(grid);
  stackLabels.forEach(label => {
    const card = document.createElement("div");
    card.className = "compare-chart-card";
    const h4 = document.createElement("h4"); h4.textContent = label; card.appendChild(h4);
    const wrap = document.createElement("div"); wrap.className = "compare-chart-wrap"; card.appendChild(wrap);
    const canvas = document.createElement("canvas");
    const id = containerId + "-" + label.replace(/[^a-zA-Z0-9]/g, "_");
    canvas.id = id; wrap.appendChild(canvas); grid.appendChild(card);
    buildFn(id, label);
  });
}

// ── HTML heatmap helper ────────────────────────────────────────────────────────
function colorCell(val, max) {
  if (val == null || isNaN(val)) return "background:#ccc;color:#666";
  const v = Math.min(1, val / (max || 100));
  const r = Math.round(255 * Math.min(1, 2 * (1 - v)));
  const g = Math.round(200 * Math.min(1, 2 * v));
  const b = 50;
  return `background:rgb(${r},${g},${b});color:${v > 0.5 ? "#fff" : "#111"}`;
}
function buildHeatmapTable(containerId, rows, cols, cellFn, rowLabel, colLabel) {
  if (_exportFastMode) return;
  const wrap = document.getElementById(containerId);
  if (!wrap) return;
  let html = `<div class="compare-heatmap-scroll"><table class="compare-heatmap-table"><thead><tr><th>${rowLabel || ""}</th>`;
  cols.forEach(c => { html += `<th>${c}</th>`; });
  html += "</tr></thead><tbody>";
  rows.forEach(row => {
    html += `<tr><td><strong>${row}</strong></td>`;
    cols.forEach(col => {
      const { val, label } = cellFn(row, col);
      html += `<td style="${colorCell(val, 100)}">${label}</td>`;
    });
    html += "</tr>";
  });
  html += "</tbody></table></div>";
  wrap.innerHTML = html;
}

// ══════════════════════════════════════════════════════════════════════════════
// SHARED HELPERS — percentile + date utilities (used by ported analysis visuals)
// ══════════════════════════════════════════════════════════════════════════════
function _percentilesOf(values, points) {
  const sorted = values.slice().sort((a, b) => a - b);
  const n = sorted.length;
  if (!n) return points.map(() => null);
  return points.map(p => {
    const idx = (p / 100) * (n - 1);
    const lo = Math.floor(idx), hi = Math.ceil(idx);
    if (lo === hi) return sorted[lo];
    return sorted[lo] + (sorted[hi] - sorted[lo]) * (idx - lo);
  });
}
function _msFromIso(s) {
  if (!s) return null;
  const t = new Date(s).getTime();
  return Number.isNaN(t) ? null : t;
}
function _fmtDateShort(ms) {
  if (ms == null || Number.isNaN(ms)) return "—";
  return new Date(ms).toISOString().slice(0, 10);
}
function _quarterKey(iso) {
  if (!iso || iso.length < 7) return null;
  const y = iso.slice(0, 4);
  const m = parseInt(iso.slice(5, 7), 10);
  if (!/^\d{4}$/.test(y) || !m || m < 1 || m > 12) return null;
  return `${y}-Q${Math.ceil(m / 3)}`;
}

// ══════════════════════════════════════════════════════════════════════════════
// PORTED FROM ANALYSIS PAGE — three new cross-stack visuals
// ══════════════════════════════════════════════════════════════════════════════

// #1 Agent debuts — Agents tab. Floating bar per agent per stack: P0 → P50.
function renderAgentDebutsChart(all, stackLabels) {
  if (_exportFastMode) return;
  const id = "chart-agent-debuts";
  if (!document.getElementById(id)) return;
  const th = getTheme();
  const topN = Math.min(filters.topAgents || 8, 10);

  const totals = {};
  all.forEach(r => {
    if (r._lbl !== "agentic") return;
    r._agents.forEach(a => { if (a !== "Generic") totals[a] = (totals[a] || 0) + 1; });
  });
  const agents = Object.entries(totals).sort((a, b) => b[1] - a[1]).slice(0, topN).map(([a]) => a);
  if (!agents.length) { destroyChart(id); return; }

  const meta = {};  // meta[stack][i] = {p0,p10,p50,n} | null
  stackLabels.forEach(lbl => {
    meta[lbl] = agents.map(agent => {
      const times = all
        .filter(r => (r._stack || r.stack) === lbl && r._lbl === "agentic" && r._agents.includes(agent) && r._first_signal_at)
        .map(r => _msFromIso(r._first_signal_at))
        .filter(v => v != null);
      if (!times.length) return null;
      const [p0, p10, p50] = _percentilesOf(times, [0, 10, 50]);
      return { p0, p10, p50, n: times.length };
    });
  });

  const datasets = stackLabels.map(lbl => ({
    label: lbl,
    data: meta[lbl].map(m => m ? [m.p0, m.p50] : null),
    backgroundColor: stackColorForLabel(lbl) + "cc",
    borderColor: stackColorForLabel(lbl),
    borderWidth: 1,
    borderRadius: 3,
    _meta: meta[lbl],
    _drillRows: agents.map(agent =>
      all.filter(r =>
        (r._stack || r.stack) === lbl &&
        r._lbl === "agentic" &&
        r._agents.includes(agent) &&
        r._first_signal_at
      )
    ),
    _drillTitle: idx => `${lbl} — ${agents[idx]}`,
    _drillSubtitle: idx => `Agentic repos in ${lbl} where ${agents[idx]} was detected`,
    _drillBody: renderDebutDrawerBody,
  }));

  // Clamp X range to the actual data span so the real range isn't compressed
  // against the Unix-epoch default baseline.
  const allTimes = [];
  stackLabels.forEach(lbl => meta[lbl].forEach(m => { if (m) { allTimes.push(m.p0, m.p50); } }));
  let xmin, xmax;
  if (allTimes.length) {
    xmin = Math.min(...allTimes);
    xmax = Math.max(...allTimes);
    const pad = Math.max((xmax - xmin) * 0.05, 1000 * 60 * 60 * 24 * 30);  // 5% or 30 days
    xmin -= pad; xmax += pad;
  }

  mkChart(id, "bar", { labels: agents, datasets }, commonOpts({
    indexAxis: "y",
    plugins: {
      legend: { position: "top", labels: { color: th.text } },
      tooltip: { callbacks: {
        label: ctx => {
          const m = ctx.dataset._meta[ctx.dataIndex];
          if (!m) return `${ctx.dataset.label}: no data`;
          return [
            `${ctx.dataset.label} (n=${m.n.toLocaleString()} repos)`,
            `P0 (earliest):  ${_fmtDateShort(m.p0)}`,
            `P10:            ${_fmtDateShort(m.p10)}`,
            `Median (P50):   ${_fmtDateShort(m.p50)}`,
          ];
        }
      } },
    },
    scales: {
      x: {
        type: "linear",
        min: xmin,
        max: xmax,
        beginAtZero: false,
        ticks: { color: th.text, callback: v => _fmtDateShort(v).slice(0, 7) },
        grid: { color: th.grid },
        title: { display: true, text: "First-signal date (bar spans earliest → median)", color: th.text },
      },
      y: { ticks: { color: th.text }, grid: { display: false } },
    },
  }));
}

// Agent Pioneer Repo — Creation vs First Signal.
// For each top agent, the pioneer repo in each stack (= the repo with the
// earliest first_signal_at for that agent). Bar spans that pioneer repo's
// repo_created_at → its first_signal_at.
function renderAgentPioneerLagChart(all, stackLabels) {
  if (_exportFastMode) return;
  const id = "chart-agent-pioneer-lag";
  if (!document.getElementById(id)) return;
  const th = getTheme();
  const topN = Math.min(filters.topAgents || 8, 10);

  const totals = {};
  all.forEach(r => {
    if (r._lbl !== "agentic") return;
    r._agents.forEach(a => { if (a !== "Generic") totals[a] = (totals[a] || 0) + 1; });
  });
  const agents = Object.entries(totals).sort((a, b) => b[1] - a[1]).slice(0, topN).map(([a]) => a);
  if (!agents.length) { destroyChart(id); return; }

  // meta[stack][i] = { createdMs, signalMs, fullName, gapDays } | null
  const meta = {};
  stackLabels.forEach(lbl => {
    meta[lbl] = agents.map(agent => {
      const cands = all.filter(r =>
        (r._stack || r.stack) === lbl &&
        r._lbl === "agentic" &&
        r._agents.includes(agent) &&
        r._first_signal_at &&
        r._repo_created_at
      );
      if (!cands.length) return null;
      let pioneer = null, bestMs = Infinity;
      for (const r of cands) {
        const ms = _msFromIso(r._first_signal_at);
        if (ms != null && ms < bestMs) { bestMs = ms; pioneer = r; }
      }
      if (!pioneer) return null;
      const signalMs  = _msFromIso(pioneer._first_signal_at);
      const createdMs = _msFromIso(pioneer._repo_created_at);
      if (signalMs == null || createdMs == null) return null;
      const gapDays = Math.round((signalMs - createdMs) / (1000 * 60 * 60 * 24));
      return { createdMs, signalMs, fullName: (pioneer.full_name || "").trim(), gapDays };
    });
  });

  // Dumbbell: one line dataset per (stack, agent) with 2 points (created, signal).
  // Hollow circle at created, filled circle at signal, thick connector between.
  const datasets = [];
  stackLabels.forEach(lbl => {
    const color = stackColorForLabel(lbl);
    meta[lbl].forEach((m, i) => {
      if (!m) return;
      // Find the actual pioneer repo row to spotlight
      const pioneerRow = all.find(r =>
        (r._stack || r.stack) === lbl &&
        r._lbl === "agentic" &&
        r._agents.includes(agents[i]) &&
        (r.full_name || "").trim() === (m.fullName || "")
      );
      const spotlight = pioneerRow ? [pioneerRow] : [];
      datasets.push({
        label: lbl,
        type: "line",
        data: [
          { x: m.createdMs, y: agents[i] },
          { x: m.signalMs,  y: agents[i] },
        ],
        borderColor: color,
        backgroundColor: color,
        borderWidth: 3,
        showLine: true,
        pointRadius: 7,
        pointHoverRadius: 10,
        pointBackgroundColor: [th.surface, color],
        pointBorderColor: color,
        pointBorderWidth: 2,
        _meta: m,
        _stack: lbl,
        _agent: agents[i],
        _drillRows: [spotlight, spotlight],
        _drillTitle: `Pioneer repo — ${agents[i]} in ${lbl}`,
        _drillSubtitle: `The repo in ${lbl} with the earliest first-signal for ${agents[i]}`,
        _drillBody: (host, rows) => renderPioneerDrawerBody(host, rows, { stack: lbl, agent: agents[i] }),
      });
    });
  });

  const allTimes = [];
  stackLabels.forEach(lbl => meta[lbl].forEach(m => { if (m) { allTimes.push(m.createdMs, m.signalMs); } }));
  let xmin, xmax;
  if (allTimes.length) {
    xmin = Math.min(...allTimes);
    xmax = Math.max(...allTimes);
    const pad = Math.max((xmax - xmin) * 0.05, 1000 * 60 * 60 * 24 * 30);
    xmin -= pad; xmax += pad;
  }

  mkChart(id, "scatter", { datasets }, commonOpts({
    plugins: {
      legend: {
        position: "top",
        labels: {
          color: th.text,
          filter: (item, data) => {
            const firstIdx = data.datasets.findIndex(d => d.label === item.text);
            return firstIdx === item.datasetIndex;
          },
        },
        onClick: (e, legendItem, legend) => {
          const ci = legend.chart;
          const label = legendItem.text;
          const matchingIdx = ci.data.datasets
            .map((d, i) => d.label === label ? i : -1)
            .filter(i => i >= 0);
          if (!matchingIdx.length) return;
          const anyVisible = matchingIdx.some(i => ci.isDatasetVisible(i));
          matchingIdx.forEach(i => { if (anyVisible) ci.hide(i); else ci.show(i); });
          ci.update();
        },
      },
      tooltip: {
        callbacks: {
          title: () => "",
          label: ctx => {
            const ds = ctx.dataset;
            const m = ds._meta;
            const which = ctx.dataIndex === 0 ? "◯ repo created" : "● first signal";
            return [
              `${ds._stack} — ${ds._agent}  (${which})`,
              `Pioneer: ${m.fullName || "(unknown)"}`,
              `Repo created:  ${_fmtDateShort(m.createdMs)}`,
              `First signal:  ${_fmtDateShort(m.signalMs)}`,
              `Gap: ${m.gapDays.toLocaleString()} days`,
            ];
          },
        },
      },
    },
    scales: {
      x: {
        type: "linear",
        min: xmin,
        max: xmax,
        beginAtZero: false,
        ticks: { color: th.text, callback: v => _fmtDateShort(v).slice(0, 7) },
        grid: { color: th.grid },
        title: { display: true, text: "Pioneer repo: ◯ created  →  ● first signal", color: th.text },
      },
      y: {
        type: "category",
        labels: agents,
        offset: true,
        ticks: { color: th.text },
        grid: { display: false },
      },
    },
  }));
}

// #3 Intensity distribution — Depth tab. Boxplot per stack over commit_ratio.
function renderIntensityDistributionChart(all, stackLabels) {
  if (_exportFastMode) return;
  const id = "chart-intensity-distribution";
  if (!document.getElementById(id)) return;
  const th = getTheme();

  const stats = stackLabels.map(lbl => {
    const vals = all
      .filter(r => (r._stack || r.stack) === lbl && r._lbl === "agentic")
      .map(r => parseFloat(r.commit_ratio))
      .filter(v => Number.isFinite(v));
    if (!vals.length) return { lbl, n: 0, p10: 0, p25: 0, p50: 0, p75: 0, p90: 0 };
    const [p10, p25, p50, p75, p90] = _percentilesOf(vals, [10, 25, 50, 75, 90]);
    return { lbl, n: vals.length, p10, p25, p50, p75, p90 };
  });

  const colors = stackLabels.map(lbl => stackColorForLabel(lbl));

  mkChart(id, "bar", {
    labels: stackLabels,
    datasets: [
      {
        label: "P10–P90 (whiskers)",
        data: stats.map(s => [s.p10, s.p90]),
        grouped: false,
        backgroundColor: colors.map(c => c + "40"),
        borderColor: colors,
        borderWidth: 1,
        barPercentage: 0.25,
        categoryPercentage: 0.9,
      },
      {
        label: "P25–P75 (IQR box)",
        data: stats.map(s => [s.p25, s.p75]),
        grouped: false,
        backgroundColor: colors.map(c => c + "cc"),
        borderColor: colors,
        borderWidth: 1,
        barPercentage: 0.6,
        categoryPercentage: 0.9,
      },
    ],
  }, commonOpts({
    indexAxis: "y",
    plugins: {
      legend: { position: "top", labels: { color: th.text } },
      tooltip: { callbacks: {
        label: ctx => {
          const s = stats[ctx.dataIndex];
          return [
            `${s.lbl} (n=${s.n.toLocaleString()} agentic repos)`,
            `P10: ${s.p10.toFixed(2)}   P25: ${s.p25.toFixed(2)}`,
            `Median (P50): ${s.p50.toFixed(2)}`,
            `P75: ${s.p75.toFixed(2)}   P90: ${s.p90.toFixed(2)}`,
          ];
        }
      } },
    },
    scales: {
      x: { min: 0, max: 1, ticks: { color: th.text, callback: v => (+v).toFixed(2) }, grid: { color: th.grid }, title: { display: true, text: "commit_ratio (AI-authored commits ÷ all commits)", color: th.text } },
      y: { ticks: { color: th.text }, grid: { display: false } },
    },
  }));
}

// #4 Creation cohorts — Time Series tab. Grouped bar: adoption % per creation quarter per stack.
function renderCreationCohortsChart(all, stackLabels) {
  if (_exportFastMode) return;
  const id = "chart-creation-cohorts";
  if (!document.getElementById(id)) return;
  const th = getTheme();

  const MIN_N = 20;
  const quarterSet = new Set();
  const byStack = {};
  stackLabels.forEach(lbl => { byStack[lbl] = {}; });
  all.forEach(r => {
    const q = _quarterKey(r._repo_created_at);
    if (!q) return;
    const lbl = r._stack || r.stack;
    if (!byStack[lbl]) return;
    byStack[lbl][q] = byStack[lbl][q] || { total: 0, adopted: 0 };
    byStack[lbl][q].total += 1;
    if (r._lbl === "agentic") byStack[lbl][q].adopted += 1;
    quarterSet.add(q);
  });
  const quarters = [...quarterSet].sort();
  if (!quarters.length) { destroyChart(id); return; }

  const datasets = stackLabels.map(lbl => {
    const data = quarters.map(q => {
      const b = byStack[lbl][q];
      if (!b || b.total < MIN_N) return null;
      return b.adopted / b.total * 100;
    });
    const nArr = quarters.map(q => (byStack[lbl][q] || { total: 0 }).total);
    return {
      label: lbl,
      backgroundColor: stackColorForLabel(lbl) + "cc",
      borderColor: stackColorForLabel(lbl),
      borderWidth: 1,
      borderRadius: 3,
      data,
      _n: nArr,
    };
  });

  mkChart(id, "bar", { labels: quarters, datasets }, commonOpts({
    plugins: {
      legend: { position: "top", labels: { color: th.text } },
      tooltip: { callbacks: {
        label: ctx => {
          const v = ctx.parsed.y;
          const n = ctx.dataset._n[ctx.dataIndex];
          return `${ctx.dataset.label}: ${v == null ? "n/a (n<" + MIN_N + ")" : v.toFixed(1) + "%"} (n=${n.toLocaleString()})`;
        }
      } },
    },
    scales: {
      x: { ticks: { color: th.text, maxRotation: 55, minRotation: 55 }, grid: { color: th.grid }, title: { display: true, text: "Repo creation quarter", color: th.text } },
      y: { min: 0, max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid }, title: { display: true, text: "Adoption rate", color: th.text } },
    },
  }));
}

// ══════════════════════════════════════════════════════════════════════════════
// TAB 1: OVERVIEW
// ══════════════════════════════════════════════════════════════════════════════
function renderOverview() {
  const all = getFilteredRows();
  const stackLabels = [...new Set(all.map(r => r._stack || r.stack))];
  const th = getTheme();

  // Compute per-stack summary
  // `adopted` = headline AI-signal rate (agentic_present / has_signal, ~70%)
  // `commitAg` = narrower commit-ratio-based rate (commit_adoption, ~43%)
  const summary = stackLabels.map(lbl => {
    const rows = all.filter(r => (r._stack || r.stack) === lbl);
    const n    = rows.length;
    const commitAg   = rows.filter(r => r._commit_adoption === "agentic").length;
    const pervasive  = rows.filter(r => r._level === "pervasive").length;
    const consistent = rows.filter(r => r._level === "consistent").length;
    const limited    = rows.filter(r => r._level === "limited").length;
    const adopted = rows.filter(r => r._adopted).length;
    const ci   = wilsonCI(adopted, n);
    return { lbl, n, ag: commitAg, pervasive, consistent, limited, adopted, ci };
  });

  // Adoption bars
  mkChart("chart-adoption-bars", "bar", {
    labels: summary.map(s => s.lbl),
    datasets: [{
      label: "Adoption Rate",
      data: summary.map(s => s.ci.mid * 100),
      backgroundColor: summary.map(s => stackColorForLabel(s.lbl) + "cc"),
      borderColor:     summary.map(s => stackColorForLabel(s.lbl)),
      borderWidth: 2, borderRadius: 4,
      errorBars: summary.map(s => ({ lo: s.ci.lo, hi: s.ci.hi })),
    }],
  }, commonOpts({
    plugins: {
      legend: { display: false },
      tooltip: {
        callbacks: {
          label: ctx => {
            const s = summary[ctx.dataIndex];
            return [`Rate: ${pct(s.ci.mid)}`, `95% CI: [${pct(s.ci.lo)}, ${pct(s.ci.hi)}]`, `Adopted: ${s.adopted} / ${s.n}`];
          }
        }
      }
    },
    scales: {
      x: { ticks: { color: th.text }, grid: { color: th.grid } },
      y: { min: 0, max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid } },
    },
  }));

  // Summary table
  const tbody = document.getElementById("compare-summary-tbody");
  if (tbody) {
    tbody.innerHTML = summary.map((s, i) => `<tr>
      <td><span class="compare-stack-dot" style="background:${stackColorForLabel(s.lbl)}"></span>${s.lbl}</td>
      <td>${s.n.toLocaleString()}</td>
      <td>${s.adopted.toLocaleString()}</td>
      <td>${s.ag.toLocaleString()}</td>
      <td>${s.pervasive.toLocaleString()}</td>
      <td><strong>${pct(s.ci.mid)}</strong></td>
      <td>${pct(s.ci.lo)}</td>
      <td>${pct(s.ci.hi)}</td>
    </tr>`).join("");
  }

  renderKpiGrid(all);
  renderAdoptionDepthChart(all, stackLabels);
  renderChannelBreadthChart(all);
  renderAgentsMdExclusionChart(all, stackLabels);
}

function renderAgentsMdExclusionChart(all, stackLabels) {
  if (_exportFastMode) return;
  const th = getTheme();
  const canvas = document.getElementById("chart-agents-md-exclusion");
  const tableHost = document.getElementById("chart-agents-md-exclusion-table");
  if (!canvas) return;
  // Only render if at least one stack has the agents_md_only column populated.
  const haveSignal = all.some(r => r._agents_md_only || r._agents_md_marker);
  if (!haveSignal) {
    destroyChart("chart-agents-md-exclusion");
    if (tableHost) tableHost.innerHTML = `<p class="muted" style="margin:0">Load a CSV that includes the <code>agents_md_only</code> column to see this chart.</p>`;
    return;
  }
  const rows = stackLabels.map(lbl => {
    const sub = all.filter(r => (r._stack || r.stack) === lbl);
    const n     = sub.length;
    const named = sub.filter(r => r._ai_present).length;
    const onlyMd = sub.filter(r => r._agents_md_only).length;
    return {
      lbl, n, named, onlyMd,
      namedPct:    n ? named  / n * 100 : 0,
      onlyMdPct:   n ? onlyMd / n * 100 : 0,
      includedPct: n ? (named + onlyMd) / n * 100 : 0,
    };
  });
  mkChart("chart-agents-md-exclusion", "bar", {
    labels: rows.map(r => r.lbl),
    datasets: [
      {
        label: "Named-agent rate (current agentic_present)",
        data: rows.map(r => r.namedPct),
        backgroundColor: rows.map(r => stackColorForLabel(r.lbl) + "cc"),
        borderColor:     rows.map(r => stackColorForLabel(r.lbl)),
        borderWidth: 1,
        borderRadius: 2,
      },
      {
        label: "AGENTS.md-only addition (excluded)",
        data: rows.map(r => r.onlyMdPct),
        backgroundColor: rows.map(r => stackColorForLabel(r.lbl) + "55"),
        borderColor:     rows.map(r => stackColorForLabel(r.lbl)),
        borderWidth: 1,
        borderRadius: 2,
      },
    ],
  }, commonOpts({
    indexAxis: "y",
    plugins: {
      legend: { position: "bottom", labels: { color: th.text } },
      tooltip: {
        callbacks: {
          label: ctx => {
            const r = rows[ctx.dataIndex];
            if (ctx.datasetIndex === 0) return `Named agents: ${r.named.toLocaleString()} / ${r.n.toLocaleString()}  (${pct(r.namedPct/100)})`;
            return `AGENTS.md-only: +${r.onlyMd.toLocaleString()}  (${pct(r.onlyMdPct/100)}) → included total ${pct(r.includedPct/100)}`;
          }
        }
      }
    },
    scales: {
      x: { stacked: true, min: 0, max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid } },
      y: { stacked: true, ticks: { color: th.text }, grid: { color: th.grid } },
    },
  }));
  if (tableHost) {
    tableHost.innerHTML = `
      <table class="data-table" style="width:100%;font-size:.85rem">
        <thead><tr>
          <th>Stack</th><th>Repos</th>
          <th>Named-agent (current)</th>
          <th>AGENTS.md-only excluded</th>
          <th>Included total</th>
        </tr></thead>
        <tbody>
          ${rows.map(r => `<tr>
            <td><span class="compare-stack-dot" style="background:${stackColorForLabel(r.lbl)}"></span>${r.lbl}</td>
            <td>${r.n.toLocaleString()}</td>
            <td>${r.named.toLocaleString()} (${pct(r.namedPct/100)})</td>
            <td>+${r.onlyMd.toLocaleString()} (${pct(r.onlyMdPct/100)})</td>
            <td><strong>${(r.named + r.onlyMd).toLocaleString()} (${pct(r.includedPct/100)})</strong></td>
          </tr>`).join("")}
        </tbody>
      </table>`;
  }
}

// ── Overview extras ───────────────────────────────────────────────────────────
function renderKpiGrid(all) {
  if (_exportFastMode) return;
  const host = document.getElementById("compare-kpi-grid");
  const noteHost = document.getElementById("compare-kpi-note");
  if (!host) return;
  const n = all.length;
  if (!n) {
    host.innerHTML = "";
    if (noteHost) noteHost.innerHTML = "";
    return;
  }
  const aiPresent     = all.filter(r => r._ai_present).length;
  const commitAgentic = all.filter(r => r._commit_adoption === "agentic").length;
  const latent        = aiPresent - commitAgentic;
  const latentShare   = aiPresent ? latent / aiPresent * 100 : 0;
  const multiAgent = all.filter(r => r._agent_count_named > 1).length;
  const authored = all.filter(r => toFloat(r.commit_ratio) > 0).length;
  const withCountry = all.filter(r => r._country).length;
  const avgChannels = all.reduce((s, r) => s + (r._channels_count || 0), 0) / n;
  const distinctPrimary = new Set(all.filter(r => r._primary_agent).map(r => r._primary_agent)).size;
  const kpis = [
    { label: "Broad adoption",     value: pct(aiPresent / n),              sub: `${aiPresent.toLocaleString()} of ${n.toLocaleString()} — any named AI-tool trace (<code>agentic_present</code>)`,
      drill: { title: "Broad adoption", subtitle: "Repos with any named AI-tool trace (agentic_present)", rows: () => all.filter(r => r._ai_present) } },
    { label: "Committing cohort",  value: pct(commitAgentic / n),          sub: `${commitAgentic.toLocaleString()} of ${n.toLocaleString()} — AI authored commits (<code>commit_adoption</code>)`,
      drill: { title: "Committing cohort", subtitle: "Repos with AI-authored commits (commit_adoption = agentic)", rows: () => all.filter(r => r._commit_adoption === "agentic") } },
    { label: "Repos",              value: n.toLocaleString(),              sub: "in dataset",
      drill: { title: "All repos", subtitle: "Full filtered dataset", rows: () => all } },
    { label: "Multi-agent",        value: pct(multiAgent / n),             sub: `${multiAgent.toLocaleString()} repos ≥2 named agents (Generic excluded)`,
      drill: { title: "Multi-agent repos", subtitle: "Repos with ≥2 named agents (Generic excluded)", rows: () => all.filter(r => r._agent_count_named > 1) } },
    { label: "Authored commits",   value: pct(authored / n),               sub: `${authored.toLocaleString()} repos with commit_ratio>0`,
      drill: { title: "Repos with AI-authored commits", subtitle: "commit_ratio > 0", rows: () => all.filter(r => toFloat(r.commit_ratio) > 0) } },
    { label: "Country-tagged",     value: pct(withCountry / n),            sub: `${withCountry.toLocaleString()} repos`,
      drill: { title: "Country-tagged repos", subtitle: "Repos with a resolved owner country", rows: () => all.filter(r => r._country) } },
    { label: "Avg channels fired", value: avgChannels.toFixed(1),          sub: "out of 8" },
    { label: "Agent families",     value: String(distinctPrimary),         sub: "distinct primaries",
      drill: { title: "Agent-family primaries", subtitle: "Repos grouped by primary agent (first row per family shown)", rows: () => all.filter(r => r._primary_agent) } },
  ];
  host.innerHTML = kpis.map((k, i) => {
    const drillable = k.drill ? " gc-drillable" : "";
    const dataIdx = k.drill ? ` data-drill-idx="${i}" tabindex="0" role="button"` : "";
    return `
    <div class="compare-kpi${drillable}"${dataIdx}>
      <p class="compare-kpi-label">${k.label}</p>
      <div class="compare-kpi-value">${k.value}</div>
      <div class="compare-kpi-sub">${k.sub}</div>
    </div>`;
  }).join("");
  // Wire KPI clicks
  host.querySelectorAll(".compare-kpi.gc-drillable").forEach(tile => {
    const idx = parseInt(tile.dataset.drillIdx, 10);
    const k = kpis[idx];
    if (!k || !k.drill) return;
    const open = () => {
      const rows = k.drill.rows();
      openDrillDrawer({ title: k.drill.title, subtitle: k.drill.subtitle, rows, body: renderKpiDrawerBody });
    };
    tile.addEventListener("click", open);
    tile.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });
  });
  if (noteHost) {
    noteHost.innerHTML = aiPresent
      ? `<strong>${latentShare.toFixed(1)}% of broad adopters are latent</strong> — tooling set up or evidence of trial, but no AI-authored commits yet (${latent.toLocaleString()} repos). Timeline charts use the committing cohort because latent adopters lack a reliable adoption date.`
      : "";
  }
}

function renderAdoptionDepthChart(all, stackLabels) {
  const th = getTheme();
  const have = all.some(r => ADOPTION_DEPTH_ORDER.includes(r._level));
  if (!have) { destroyChart("chart-adoption-depth"); return; }
  const datasets = ADOPTION_DEPTH_ORDER.map(lvl => ({
    label: lvl,
    data: stackLabels.map(lbl => {
      const rows = all.filter(r => (r._stack || r.stack) === lbl);
      return rows.length ? rows.filter(r => r._level === lvl).length / rows.length * 100 : 0;
    }),
    backgroundColor: ADOPTION_DEPTH_COLORS[lvl] + "cc",
    borderRadius: 2,
  }));
  mkChart("chart-adoption-depth", "bar", { labels: stackLabels, datasets }, commonOpts({
    scales: {
      x: { stacked: true, ticks: { color: th.text }, grid: { color: th.grid } },
      y: { stacked: true, max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid } },
    },
  }));
}

// Only channels backed by a `has_<channel>_evidence` column are reliable across
// stacks. The `channels_fired` pipe-list field is a per-pipeline artifact: the
// JS/TS pipeline populates it for ~every row with ~every channel (a "channel
// was tested" flag, not "fired"), so counting it inflates the JS/TS bars to
// near 100% on every channel. The has_*_evidence columns are consistent.
const CHANNEL_ORDER = ["file","commit_trailer","pr_metadata","author","branch"];
function renderChannelBreadthChart(all) {
  if (_exportFastMode) return;
  const th = getTheme();
  const id = "chart-channel-breadth";
  if (!all.length) { destroyChart(id); return; }
  const norm = isNormalized(id);
  const stackLabels = [...new Set(all.map(r => r._stack || r.stack))];
  const stackRaw = {}, stackTotal = {};
  stackLabels.forEach(lbl => {
    const srows = all.filter(r => (r._stack || r.stack) === lbl);
    stackTotal[lbl] = srows.length || 1;
    stackRaw[lbl] = CHANNEL_ORDER.map(ch => {
      const key = "has_" + ch + "_evidence";
      return srows.filter(r => String(r[key] || "").toLowerCase() === "true").length;
    });
  });
  const datasets = stackLabels.map(lbl => ({
    label: lbl,
    data: norm ? stackRaw[lbl].map(v => v / stackTotal[lbl] * 100) : stackRaw[lbl],
    backgroundColor: stackColorForLabel(lbl) + "cc",
    borderColor: stackColorForLabel(lbl),
    borderWidth: 1, borderRadius: 2,
  }));
  mkChart(id, "bar", { labels: CHANNEL_ORDER, datasets }, commonOpts({
    plugins: {
      tooltip: {
        callbacks: {
          label: ctx => {
            const lbl = ctx.dataset.label;
            const raw = stackRaw[lbl][ctx.dataIndex];
            const p = raw / stackTotal[lbl];
            return `${lbl}: ${raw.toLocaleString()} repos (${pct(p)})`;
          }
        }
      }
    },
    scales: {
      x: { ticks: { color: th.text }, grid: { color: th.grid }, title: { display: true, text: "Channel", color: th.text } },
      y: norm
        ? { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid }, title: { display: true, text: "% of stack firing channel", color: th.text } }
        : { ticks: { color: th.text }, grid: { color: th.grid }, title: { display: true, text: "Repos firing channel", color: th.text } },
    },
  }));
  markNormalizable(id);
}

// ══════════════════════════════════════════════════════════════════════════════
// TAB 2: AGENTS
// ══════════════════════════════════════════════════════════════════════════════
async function renderAgents() {
  const all = getFilteredRows();
  const stackLabels = [...new Set(all.map(r => r._stack || r.stack))];
  const th = getTheme();
  const topN = filters.topAgents;
  const setProgress = () => {};  // No-op: loader shows animated dots only.
  const TOTAL = 10;

  renderAgentLifecycleChart(all, stackLabels);
  setProgress(1, TOTAL); await yieldToBrowser();
  renderAgentConcentrationChart(all);
  setProgress(2, TOTAL); await yieldToBrowser();
  renderPrimaryAgentChart(all, stackLabels);
  setProgress(3, TOTAL); await yieldToBrowser();

  // Top agents — single grouped chart across stacks
  (() => {
    const id = "chart-agents-top-combined";
    if (!document.getElementById(id)) return;
    const norm = isNormalized(id);
    const denom = getDenominator(id);
    const perStackRows = {};
    const perStackDenom = {};
    stackLabels.forEach(lbl => {
      const stackRows = all.filter(r => (r._stack || r.stack) === lbl);
      const base = denom === "agentic" ? stackRows.filter(r => r._lbl === "agentic") : stackRows;
      perStackRows[lbl] = base;
      perStackDenom[lbl] = base.length || 1;
    });
    const totalCounts = {};
    stackLabels.forEach(lbl => {
      perStackRows[lbl].forEach(r => r._agents.forEach(a => { totalCounts[a] = (totalCounts[a] || 0) + 1; }));
    });
    const agents = Object.entries(totalCounts).sort((a, b) => b[1] - a[1]).slice(0, topN).map(([a]) => a).reverse();
    if (!agents.length) { destroyChart(id); return; }
    const rawByStack = {};
    stackLabels.forEach(lbl => {
      const c = {};
      perStackRows[lbl].forEach(r => r._agents.forEach(a => { c[a] = (c[a] || 0) + 1; }));
      rawByStack[lbl] = agents.map(a => c[a] || 0);
    });
    const baseName = denom === "agentic" ? "agentic repos" : "stack";
    const datasets = stackLabels.map(lbl => {
      const raw = rawByStack[lbl];
      const n = perStackDenom[lbl];
      return {
        label: `${lbl} (n=${n.toLocaleString()})`,
        data: norm ? raw.map(v => v / n * 100) : raw,
        _raw: raw, _n: n,
        backgroundColor: stackColorForLabel(lbl) + "cc",
        borderColor: stackColorForLabel(lbl),
        borderWidth: 1,
        borderRadius: 3,
      };
    });
    mkChart(id, "bar", { labels: agents, datasets }, commonOpts({
      indexAxis: "y",
      plugins: {
        legend: { position: "top", labels: { color: th.text } },
        tooltip: { callbacks: { label: ctx => {
          const ds = ctx.dataset;
          const c = ds._raw[ctx.dataIndex];
          return `${ds.label}: ${c.toLocaleString()} (${pct(c / ds._n)} of ${baseName})`;
        } } },
      },
      scales: {
        x: norm
          ? { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid }, title: { display: true, text: `% of ${baseName}`, color: th.text } }
          : { ticks: { color: th.text }, grid: { color: th.grid }, title: { display: true, text: "Repos", color: th.text } },
        y: { ticks: { color: th.text }, grid: { display: false } },
      },
    }));
    markNormalizable(id, { denominator: true });
  })();
  setProgress(4, TOTAL); await yieldToBrowser();

  renderToolLoyaltyChart(all, stackLabels);
  setProgress(5, TOTAL); await yieldToBrowser();
  renderAgentDiversityChart(all, stackLabels);
  setProgress(6, TOTAL); await yieldToBrowser();

  // Commit density buckets
  const agentic = all.filter(r => r._lbl === "agentic" && r._density != null);
  const bucketData = stackLabels.map((lbl, si) => {
    const rows = agentic.filter(r => (r._stack || r.stack) === lbl);
    if (!rows.length) return null;
    const n = rows.length;
    return {
      label: lbl,
      data: DENSITY_BUCKET_ORDER.map(b => rows.filter(r => densityBucket(r._density) === b).length / n * 100),
      backgroundColor: stackColorForLabel(lbl) + "cc",
      borderColor: stackColorForLabel(lbl), borderWidth: 1, borderRadius: 3,
    };
  }).filter(Boolean);
  if (bucketData.length) {
    mkChart("chart-commit-depth", "bar", { labels: DENSITY_BUCKET_ORDER, datasets: bucketData },
      commonOpts({ scales: { x: { ticks: { color: th.text }, grid: { color: th.grid } }, y: { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid } } } }));
  } else {
    destroyChart("chart-commit-depth");
    const el = document.getElementById("chart-commit-depth");
    if (el && el.parentNode) { const p = document.createElement("p"); p.className = "muted"; p.textContent = "No commit_ratio data in uploaded CSVs."; el.parentNode.replaceChild(p, el); }
  }
  setProgress(7, TOTAL); await yieldToBrowser();

  // Density histogram per stack
  buildCompareSlots("compare-commit-density-hist-stacks", stackLabels, (id, lbl) => {
    const rows = agentic.filter(r => (r._stack || r.stack) === lbl);
    if (!rows.length) return;
    const bins = 20; const binWidth = 1 / bins;
    const counts = new Array(bins).fill(0);
    rows.forEach(r => { const bi = Math.min(bins - 1, Math.floor(r._density / binWidth)); counts[bi]++; });
    const labels = Array.from({ length: bins }, (_, i) => pct(i * binWidth, 0));
    mkChart(id, "bar", {
      labels,
      datasets: [{ label: "Repos", data: counts, backgroundColor: stackColorForLabel(lbl) + "cc", borderColor: stackColorForLabel(lbl), borderWidth: 1, borderRadius: 2 }],
    }, commonOpts({ plugins: { legend: { display: false } },
      scales: { x: { ticks: { color: th.text, maxTicksLimit: 10 }, grid: { color: th.grid } }, y: { ticks: { color: th.text }, grid: { color: th.grid } } } }));
  });
  setProgress(8, TOTAL); await yieldToBrowser();

  // Density by agent — single grouped chart across stacks
  (() => {
    const id = "chart-density-by-agent-combined";
    if (!document.getElementById(id)) return;
    const perStackStats = {};
    const unionCounts = {};
    stackLabels.forEach(lbl => {
      const rows = agentic.filter(r => (r._stack || r.stack) === lbl);
      const counts = {};
      rows.forEach(r => r._agents.forEach(a => { counts[a] = (counts[a] || 0) + 1; }));
      const topAgents = Object.entries(counts).sort((a, b) => b[1] - a[1]).slice(0, filters.topDensity).map(([a]) => a);
      const perAgent = {};
      topAgents.forEach(agent => {
        const densities = rows.filter(r => r._agents.includes(agent)).map(r => r._density).sort((a, b) => a - b);
        if (densities.length < 3) return;
        perAgent[agent] = {
          med: densities[Math.floor(densities.length / 2)],
          q1:  densities[Math.floor(densities.length / 4)],
          q3:  densities[Math.floor(3 * densities.length / 4)],
          n: densities.length,
        };
        unionCounts[agent] = (unionCounts[agent] || 0) + densities.length;
      });
      perStackStats[lbl] = perAgent;
    });
    const agents = Object.entries(unionCounts).sort((a, b) => b[1] - a[1]).slice(0, filters.topDensity).map(([a]) => a);
    if (!agents.length) { destroyChart(id); return; }
    // Order rows by the max median across stacks (ascending) for a readable layout.
    const sortedAgents = agents.slice().sort((a, b) => {
      const ma = Math.max(...stackLabels.map(l => (perStackStats[l][a]?.med ?? -1)));
      const mb = Math.max(...stackLabels.map(l => (perStackStats[l][b]?.med ?? -1)));
      return ma - mb;
    });
    const datasets = stackLabels.map(lbl => {
      const data = sortedAgents.map(a => {
        const s = perStackStats[lbl][a];
        return s ? s.med * 100 : null;
      });
      const errorBars = sortedAgents.map(a => {
        const s = perStackStats[lbl][a];
        return s ? { lo: s.q1, hi: s.q3 } : null;
      });
      const _stats = sortedAgents.map(a => perStackStats[lbl][a] || null);
      return {
        label: lbl,
        data,
        errorBars,
        _stats,
        backgroundColor: stackColorForLabel(lbl) + "cc",
        borderColor: stackColorForLabel(lbl),
        borderWidth: 1, borderRadius: 3,
      };
    });
    mkChart(id, "bar", { labels: sortedAgents, datasets }, commonOpts({
      indexAxis: "y",
      plugins: {
        legend: { position: "top", labels: { color: th.text } },
        tooltip: { callbacks: { label: ctx => {
          const s = ctx.dataset._stats[ctx.dataIndex];
          if (!s) return `${ctx.dataset.label}: no data`;
          return [`${ctx.dataset.label}`, `Median: ${pct(s.med)}`, `IQR: ${pct(s.q1)} – ${pct(s.q3)}`, `n: ${s.n}`];
        } } },
      },
      scales: {
        x: { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid }, title: { display: true, text: "Median AI commit density", color: th.text } },
        y: { ticks: { color: th.text }, grid: { display: false } },
      },
    }));
  })();

  setProgress(9, TOTAL); await yieldToBrowser();

  renderAdoptionPerAgent(all, stackLabels);
  await yieldToBrowser();
  renderPaidVsFreeChart(all, stackLabels);
  await yieldToBrowser();
  renderAgentFamiliesTreemap(all);
  await yieldToBrowser();
  renderAgentDebutsChart(all, stackLabels);
  await yieldToBrowser();
  renderAgentPioneerLagChart(all, stackLabels);
  setProgress(10, TOTAL);
}

// ── Agent families treemap ────────────────────────────────────────────────────
function renderAgentFamiliesTreemap(all) {
  if (_exportFastMode) return;
  const canvas = document.getElementById("chart-agent-families-treemap");
  if (!canvas) return;
  const th = getTheme();
  // Count touches per agent across all stacks.
  const counts = {};
  all.forEach(r => r._agents.forEach(a => {
    if (!a || a === "Rejected/noise") return;
    if (a === "Generic" && filters.hideGeneric) return;
    counts[a] = (counts[a] || 0) + 1;
  }));
  const tree = Object.entries(counts).map(([agent, n]) => {
    const bucket = pricingBucketForAgent(agent);
    const entry = AGENT_CATEGORY[agent.toLowerCase()];
    return {
      agent,
      n,
      bucket,
      cat: entry ? entry.cat : "Unknown",
    };
  }).sort((a, b) => b.n - a.n);
  if (!tree.length) { destroyChart("chart-agent-families-treemap"); return; }
  const existing = charts["chart-agent-families-treemap"];
  if (existing) { existing.destroy(); delete charts["chart-agent-families-treemap"]; }
  charts["chart-agent-families-treemap"] = new Chart(canvas.getContext("2d"), {
    type: "treemap",
    data: {
      datasets: [{
        tree,
        key: "n",
        borderWidth: 0.5,
        borderColor: th.grid || "#ccc",
        spacing: 1,
        backgroundColor: ctx => {
          if (ctx.type !== "data") return "transparent";
          const d = ctx.raw && ctx.raw._data;
          const b = d ? d.bucket : "Unclassified";
          return (PRICING_COLORS[b] || "#BDBDBD") + "cc";
        },
        labels: {
          display: true,
          color: "#111",
          font: { size: 11, weight: "600" },
          formatter: ctx => {
            const d = ctx.raw && ctx.raw._data;
            if (!d) return "";
            if (ctx.raw.w < 55 || ctx.raw.h < 24) return "";
            return [`${d.agent}`, `${d.n.toLocaleString()} · ${d.cat}`];
          },
          overflow: "hidden",
          align: "center",
          position: "middle",
        },
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            title: items => {
              const d = items[0].raw && items[0].raw._data;
              return d ? d.agent : "";
            },
            label: ctx => {
              const d = ctx.raw && ctx.raw._data;
              if (!d) return "";
              return [
                `Bucket: ${d.bucket} (${d.cat})`,
                `Repos touching: ${d.n.toLocaleString()}`,
              ];
            },
          },
        },
      },
    },
  });
}

// ── Adoption Depth per Agent ──────────────────────────────────────────────────
function renderAdoptionPerAgent(all, stackLabels) {
  const canvas = document.getElementById("chart-adoption-per-agent");
  if (!canvas) return;
  const th = getTheme();
  const topN = filters.topAgents || 8;
  const MIN_N = 20;
  // Pick top agents by union across stacks (same convention as Top Agents chart).
  const totalCounts = {};
  all.forEach(r => r._agents.forEach(a => {
    if (!a || a === "Rejected/noise") return;
    if (a === "Generic" && filters.hideGeneric) return;
    totalCounts[a] = (totalCounts[a] || 0) + 1;
  }));
  const agents = Object.entries(totalCounts)
    .sort((a, b) => b[1] - a[1])
    .slice(0, topN)
    .map(([a]) => a)
    .reverse(); // reversed so highest-count agent appears at top of a horizontal bar
  if (!agents.length) { destroyChart("chart-adoption-per-agent"); return; }
  const DEEP = new Set(["consistent", "pervasive"]);
  const datasets = stackLabels.map(lbl => {
    const srows = all.filter(r => (r._stack || r.stack) === lbl);
    const data = [];
    const _raw = [];
    const _n = [];
    agents.forEach(agent => {
      const touch = srows.filter(r => r._agents.includes(agent));
      const deep = touch.filter(r => DEEP.has(r._level)).length;
      const n = touch.length;
      _n.push(n);
      _raw.push(deep);
      data.push(n >= MIN_N ? (deep / n * 100) : null);
    });
    return {
      label: lbl,
      data,
      _raw,
      _n,
      backgroundColor: stackColorForLabel(lbl) + "cc",
      borderColor: stackColorForLabel(lbl),
      borderWidth: 1,
      borderRadius: 3,
    };
  });
  mkChart("chart-adoption-per-agent", "bar", {
    labels: agents,
    datasets,
  }, commonOpts({
    indexAxis: "y",
    plugins: {
      legend: { position: "top", labels: { color: th.text, font: { size: 11 }, boxWidth: 10 } },
      tooltip: {
        callbacks: {
          label: ctx => {
            const n = ctx.dataset._n[ctx.dataIndex];
            const deep = ctx.dataset._raw[ctx.dataIndex];
            if (n < MIN_N) return `${ctx.dataset.label}: n=${n} (below ${MIN_N} minimum)`;
            const rate = (deep / n * 100).toFixed(1);
            return `${ctx.dataset.label}: ${deep.toLocaleString()} / ${n.toLocaleString()} deep (${rate}%)`;
          },
        },
      },
    },
    scales: {
      x: { min: 0, max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid }, title: { display: true, text: "Share of touching repos that reach Consistent or Pervasive", color: th.text } },
      y: { ticks: { color: th.text }, grid: { display: false } },
    },
  }));
}

// ── Paid vs Free (adopted repos, by primary agent) ────────────────────────────
const PRICING_BUCKETS = ["Free", "Metered", "Paid-Sub", "Unclassified"];
const PRICING_COLORS = {
  "Free":         "#66BB6A",
  "Metered":      "#FFB74D",
  "Paid-Sub":     "#EF5350",
  "Unclassified": "#BDBDBD",
};
function pricingBucketForAgent(name) {
  if (!name) return "Unclassified";
  const entry = AGENT_CATEGORY[String(name).trim().toLowerCase()];
  if (!entry) return "Unclassified";
  if (entry.cat === "C3") return "Metered";
  if (FREE_CATS.has(entry.cat)) return "Free";
  if (entry.cat === "C4" || entry.cat === "C5") return "Paid-Sub";
  return "Unclassified"; // X, Unknown, C3-P if any
}

function renderPaidVsFreeChart(all, stackLabels) {
  const canvas = document.getElementById("chart-paid-vs-free");
  if (!canvas) return;
  const th = getTheme();
  const perStack = stackLabels.map(lbl => {
    const adopted = all.filter(r => (r._stack || r.stack) === lbl && r._adopted);
    const counts = { Free: 0, Metered: 0, "Paid-Sub": 0, Unclassified: 0 };
    adopted.forEach(r => { counts[pricingBucketForAgent(r._primary_agent)]++; });
    const total = adopted.length || 1;
    return { lbl, counts, total, n: adopted.length };
  });
  const datasets = PRICING_BUCKETS.map(bucket => ({
    label: bucket,
    data: perStack.map(ps => ps.n ? ps.counts[bucket] / ps.total * 100 : 0),
    _raw: perStack.map(ps => ps.counts[bucket]),
    _totals: perStack.map(ps => ps.n),
    backgroundColor: PRICING_COLORS[bucket] + "cc",
    borderColor: PRICING_COLORS[bucket],
    borderWidth: 1,
    borderRadius: 2,
  }));
  mkChart("chart-paid-vs-free", "bar", {
    labels: perStack.map(ps => ps.lbl),
    datasets,
  }, commonOpts({
    indexAxis: "y",
    plugins: {
      legend: { position: "bottom", labels: { color: th.text, font: { size: 11 }, boxWidth: 10 } },
      tooltip: {
        callbacks: {
          label: ctx => {
            const n = ctx.dataset._raw[ctx.dataIndex];
            const t = ctx.dataset._totals[ctx.dataIndex];
            const pctV = t ? (n / t * 100).toFixed(1) : "0";
            return `${ctx.dataset.label}: ${n.toLocaleString()} / ${t.toLocaleString()} adopted (${pctV}%)`;
          },
          title: items => {
            const ps = perStack[items[0].dataIndex];
            return `${ps.lbl} · ${ps.n.toLocaleString()} adopted repos`;
          },
        },
      },
    },
    scales: {
      x: { stacked: true, min: 0, max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid }, title: { display: true, text: "Share of adopted repos", color: th.text } },
      y: { stacked: true, ticks: { color: th.text }, grid: { display: false } },
    },
  }));
}

const PRICING_CODEBOOK_ROWS = [
  { code: "C0",      bucket: "Free",         meaning: "$0 forever via local/open models (OSS harness)" },
  { code: "C1",      bucket: "Free",         meaning: "Vendor free tier, capped, no expiry" },
  { code: "C1-P",    bucket: "Free",         meaning: "Free only for public/OSS repos" },
  { code: "C2",      bucket: "Free",         meaning: "Free for students / verified OSS / by application" },
  { code: "C3",      bucket: "Metered",      meaning: "Metered — pay only API tokens/credits, no subscription" },
  { code: "C4",      bucket: "Paid-Sub",     meaning: "Paid subscription required" },
  { code: "C5",      bucket: "Paid-Sub",     meaning: "Enterprise / sales-only / discontinued" },
  { code: "X",       bucket: "Unclassified", meaning: "Not a coding agent (framework/registry)" },
  { code: "Unknown", bucket: "Unclassified", meaning: "Could not verify" },
];
function renderPricingLegend() {
  const host = document.getElementById("chart-pricing-legend");
  if (!host) return;
  host.innerHTML = `
    <table class="data-table" style="width:100%;font-size:.85rem">
      <thead><tr><th>Code</th><th>Bucket</th><th>Meaning</th></tr></thead>
      <tbody>${PRICING_CODEBOOK_ROWS.map(r => `
        <tr>
          <td><code>${r.code}</code></td>
          <td><span style="display:inline-block;width:10px;height:10px;background:${PRICING_COLORS[r.bucket]};border-radius:2px;vertical-align:middle;margin-right:.35rem"></span>${r.bucket}</td>
          <td>${r.meaning}</td>
        </tr>`).join("")}</tbody>
    </table>`;
}

// ── Agent-tab extras ──────────────────────────────────────────────────────────
function renderAgentLifecycleChart(all, stackLabels) {
  if (_exportFastMode) return;
  const th = getTheme();
  const topN = filters.topAgents || 8;
  buildCompareSlots("compare-agent-lifecycle-stacks", stackLabels, (id, lbl) => {
    const rows = all.filter(r => (r._stack || r.stack) === lbl);
    const total = rows.length || 1;
    const everCounts = {}, currentCounts = {}, configuredCounts = {};
    rows.forEach(r => {
      r._agents.forEach(a => { everCounts[a] = (everCounts[a] || 0) + 1; });
      r._current.forEach(a => { currentCounts[a] = (currentCounts[a] || 0) + 1; });
      r._configured.forEach(a => { configuredCounts[a] = (configuredCounts[a] || 0) + 1; });
    });
    const topAgents = Object.entries(everCounts)
      .filter(([a]) => a && a !== "Rejected/noise" && !(a === "Generic" && filters.hideGeneric))
      .sort((a, b) => b[1] - a[1]).slice(0, topN).map(([a]) => a);
    if (!topAgents.length) return;
    const norm = isNormalized(id);
    const everRaw = topAgents.map(a => everCounts[a] || 0);
    const currRaw = topAgents.map(a => currentCounts[a] || 0);
    const cfgRaw  = topAgents.map(a => configuredCounts[a] || 0);
    const toPct = arr => arr.map(v => v / total * 100);
    const rawByLabel = { "Ever observed": everRaw, "Currently active": currRaw, "Currently configured": cfgRaw };
    mkChart(id, "bar", {
      labels: topAgents,
      datasets: [
        { label: "Ever observed",        data: norm ? toPct(everRaw) : everRaw, backgroundColor: "#90A4AEcc", borderRadius: 3 },
        { label: "Currently active",     data: norm ? toPct(currRaw) : currRaw, backgroundColor: "#42A5F5cc", borderRadius: 3 },
        { label: "Currently configured", data: norm ? toPct(cfgRaw)  : cfgRaw,  backgroundColor: "#1565C0cc", borderRadius: 3 },
      ],
    }, commonOpts({
      indexAxis: "y",
      plugins: {
        tooltip: { callbacks: { label: ctx => {
          const raw = rawByLabel[ctx.dataset.label][ctx.dataIndex];
          return `${ctx.dataset.label}: ${raw.toLocaleString()} repos (${pct(raw / total)})`;
        } } }
      },
      scales: {
        x: norm
          ? { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid }, title: { display: true, text: "% of stack", color: th.text } }
          : { ticks: { color: th.text }, grid: { color: th.grid }, title: { display: true, text: "Repos", color: th.text } },
        y: { ticks: { color: th.text }, grid: { display: false } },
      },
    }));
    markNormalizable(id);
  }, { tall: true });
}

function renderAgentConcentrationChart(all) {
  if (_exportFastMode) return;
  const th = getTheme();
  const id = "chart-agent-concentration";
  const rows = all.filter(r => r._agent_count_named != null);
  if (!rows.length) { destroyChart(id); return; }
  const norm = isNormalized(id);
  const buckets = ["0","1","2","3","4+"];
  const stackLabels = [...new Set(rows.map(r => r._stack || r.stack))];
  const stackRaw = {}, stackTotal = {};
  stackLabels.forEach(lbl => {
    const srows = rows.filter(r => (r._stack || r.stack) === lbl);
    stackTotal[lbl] = srows.length || 1;
    stackRaw[lbl] = buckets.map(b => b === "4+"
      ? srows.filter(r => r._agent_count_named >= 4).length
      : srows.filter(r => r._agent_count_named === parseInt(b, 10)).length);
  });
  const datasets = stackLabels.map(lbl => ({
    label: lbl,
    data: norm ? stackRaw[lbl].map(v => v / stackTotal[lbl] * 100) : stackRaw[lbl],
    backgroundColor: stackColorForLabel(lbl) + "cc",
    borderRadius: 3,
  }));
  mkChart(id, "bar", { labels: buckets, datasets }, commonOpts({
    plugins: {
      tooltip: {
        callbacks: {
          label: ctx => {
            const lbl = ctx.dataset.label;
            const raw = stackRaw[lbl][ctx.dataIndex];
            return `${lbl}: ${raw.toLocaleString()} repos (${pct(raw / stackTotal[lbl])})`;
          }
        }
      }
    },
    scales: {
      x: { stacked: !norm, ticks: { color: th.text }, grid: { color: th.grid }, title: { display: true, text: "Agent families per repo", color: th.text } },
      y: norm
        ? { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid }, title: { display: true, text: "% of stack", color: th.text } }
        : { stacked: true, ticks: { color: th.text }, grid: { color: th.grid } },
    },
  }));
  markNormalizable(id);
}

function renderToolLoyaltyChart(all, stackLabels) {
  if (_exportFastMode) return;
  // Per-stack doughnut: % of agentic repos sticking with ONE agent family
  // vs those using 2, 3, or 4+ families.
  const th = getTheme();
  const SEG_LABELS = ["Loyal (1 tool)","Dabbling (2)","Mixed (3)","Polyglot (4+)"];
  const SEG_COLORS = ["#2a9d8f","#e9c46a","#f4a261","#e76f51"];
  buildCompareSlots("compare-tool-loyalty-stacks", stackLabels, (id, lbl) => {
    const agentic = all.filter(r => (r._stack || r.stack) === lbl && r._lbl === "agentic" && r._agents.length > 0);
    if (!agentic.length) return;
    const n = agentic.length;
    const data = [
      agentic.filter(r => r._agents.length === 1).length,
      agentic.filter(r => r._agents.length === 2).length,
      agentic.filter(r => r._agents.length === 3).length,
      agentic.filter(r => r._agents.length >= 4).length,
    ];
    mkChart(id, "doughnut", {
      labels: SEG_LABELS,
      datasets: [{ data, backgroundColor: SEG_COLORS, borderWidth: 1 }],
    }, {
      responsive: true, maintainAspectRatio: false,
      plugins: {
        legend: { position: "bottom", labels: { color: th.text, font: { size: 10 }, boxWidth: 10 } },
        tooltip: { callbacks: { label: ctx => `${ctx.label}: ${ctx.raw.toLocaleString()} (${pct(ctx.raw / n)})` } },
        title: { display: true, text: `Loyal: ${pct(data[0]/n)} · n=${n.toLocaleString()}`, color: th.text, font: { size: 11 } },
      },
      cutout: "55%",
    });
  });
}

function renderAgentDiversityChart(all, stackLabels) {
  // Radar: each stack plotted on 4 diversity axes (0-100 scaled)
  //  • Shannon entropy (bits), normalised by log2(unique agents) × 100
  //  • Mean agents per agentic repo (0-4+ → 0-100)
  //  • % of agentic repos with ≥3 agents
  //  • % of agents families observed (coverage: unique agents / all agents seen globally)
  const th = getTheme();
  const host = document.getElementById("chart-agent-diversity");
  if (!host) return;
  const agenticAll = all.filter(r => r._lbl === "agentic" && r._agents.length > 0);
  const globalAgents = new Set(); agenticAll.forEach(r => r._agents.forEach(a => globalAgents.add(a)));
  const globalTotal = globalAgents.size || 1;
  const perStack = stackLabels.map(lbl => {
    const rows = agenticAll.filter(r => (r._stack || r.stack) === lbl);
    const n = rows.length || 1;
    const freq = {};
    rows.forEach(r => r._agents.forEach(a => { freq[a] = (freq[a] || 0) + 1; }));
    const total = Object.values(freq).reduce((s, v) => s + v, 0) || 1;
    const k = Object.keys(freq).length || 1;
    let ent = 0; Object.values(freq).forEach(v => { const p = v / total; if (p > 0) ent -= p * Math.log2(p); });
    const entMax = Math.log2(k) || 1;
    const entNorm = (ent / entMax) * 100;
    const mean = rows.reduce((s, r) => s + (r._agents.length || 0), 0) / n;
    const meanScaled = Math.min(1, mean / 4) * 100;  // cap at 4 agents/repo
    const polyPct = rows.filter(r => r._agents.length >= 3).length / n * 100;
    const coverage = k / globalTotal * 100;
    return { lbl, entNorm, meanScaled, polyPct, coverage, mean: mean.toFixed(2), k };
  });
  const AXES = ["Entropy", "Avg agents/repo", "% with ≥3 agents", "Family coverage"];
  mkChart("chart-agent-diversity", "radar", {
    labels: AXES,
    datasets: perStack.map((s, i) => ({
      label: s.lbl,
      data: [s.entNorm, s.meanScaled, s.polyPct, s.coverage],
      backgroundColor: stackColorForLabel(s.lbl) + "33",
      borderColor: stackColorForLabel(s.lbl),
      borderWidth: 2,
      pointBackgroundColor: stackColorForLabel(s.lbl),
      pointRadius: 3,
    })),
  }, {
    responsive: true, maintainAspectRatio: false,
    plugins: {
      legend: { labels: { color: th.text, font: { size: 11 } } },
      tooltip: {
        callbacks: {
          label: ctx => {
            const s = perStack[ctx.datasetIndex];
            if (!s) return "";
            const axis = AXES[ctx.dataIndex];
            if (axis === "Entropy")           return `Entropy: ${(s.entNorm/100 * Math.log2(s.k)).toFixed(2)} bits (${s.entNorm.toFixed(0)}% of max)`;
            if (axis === "Avg agents/repo")   return `Mean: ${s.mean} agents/repo`;
            if (axis === "% with ≥3 agents")  return `${s.polyPct.toFixed(1)}% have ≥3 families`;
            if (axis === "Family coverage")   return `${s.coverage.toFixed(0)}% of global families seen (${s.k}/${globalAgents.size})`;
            return "";
          }
        }
      }
    },
    scales: {
      r: {
        min: 0, max: 100,
        angleLines: { color: th.grid },
        grid: { color: th.grid },
        pointLabels: { color: th.text, font: { size: 11 } },
        ticks: { color: th.muted, backdropColor: "transparent", stepSize: 25, callback: v => v + "%" },
      },
    },
  });
}

function renderPrimaryAgentChart(all, stackLabels) {
  if (_exportFastMode) return;
  const th = getTheme();
  const id = "chart-primary-agent-combined";
  if (!document.getElementById(id)) return;
  const norm = isNormalized(id);
  const denom = getDenominator(id);
  const perStackRows = {};
  const perStackDenom = {};
  stackLabels.forEach(lbl => {
    const stackRows = all.filter(r => (r._stack || r.stack) === lbl);
    const base = denom === "agentic" ? stackRows.filter(r => r._lbl === "agentic") : stackRows;
    perStackRows[lbl] = base.filter(r => r._primary_agent);
    perStackDenom[lbl] = base.length || 1;
  });
  const totalCounts = {};
  stackLabels.forEach(lbl => {
    perStackRows[lbl].forEach(r => { totalCounts[r._primary_agent] = (totalCounts[r._primary_agent] || 0) + 1; });
  });
  const agents = Object.entries(totalCounts).sort((a, b) => b[1] - a[1]).slice(0, 10).map(([a]) => a);
  if (!agents.length) { destroyChart(id); return; }
  const rawByStack = {};
  stackLabels.forEach(lbl => {
    const c = {};
    perStackRows[lbl].forEach(r => { c[r._primary_agent] = (c[r._primary_agent] || 0) + 1; });
    rawByStack[lbl] = agents.map(a => c[a] || 0);
  });
  const baseName = denom === "agentic" ? "agentic repos" : "stack";
  const datasets = stackLabels.map(lbl => {
    const raw = rawByStack[lbl];
    const n = perStackDenom[lbl];
    return {
      label: `${lbl} (n=${n.toLocaleString()})`,
      data: norm ? raw.map(v => v / n * 100) : raw,
      _raw: raw,
      _n: n,
      backgroundColor: stackColorForLabel(lbl) + "cc",
      borderColor: stackColorForLabel(lbl),
      borderWidth: 1,
      borderRadius: 3,
    };
  });
  mkChart(id, "bar", { labels: agents, datasets }, commonOpts({
    indexAxis: "y",
    plugins: {
      legend: { position: "top", labels: { color: th.text } },
      tooltip: { callbacks: { label: ctx => {
        const ds = ctx.dataset;
        const c = ds._raw[ctx.dataIndex];
        return `${ds.label}: ${c.toLocaleString()} (${pct(c / ds._n)} of ${baseName})`;
      } } },
    },
    scales: {
      x: norm
        ? { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid }, title: { display: true, text: `% of ${baseName}`, color: th.text } }
        : { ticks: { color: th.text }, grid: { color: th.grid }, title: { display: true, text: "Repos", color: th.text } },
      y: { ticks: { color: th.text }, grid: { display: false } },
    },
  }));
  markNormalizable(id, { denominator: true });
}

// ══════════════════════════════════════════════════════════════════════════════
// TAB 3: GEOGRAPHY
// ══════════════════════════════════════════════════════════════════════════════

// Unified tier order: strongest → weakest → unresolved (last)
const GEO_CONF_ORDER = ["strong", "medium", "weak", "unresolved"];
const GEO_CONF_COLORS = {
  "strong":     "#1565C0",
  "medium":     "#42A5F5",
  "weak":       "#FFB74D",
  "unresolved": "#9E9E9E",
};
const GEO_CONF_LABELS = {
  "strong":     "strong (direct name / ISO / city match)",
  "medium":     "medium (regional hint)",
  "weak":       "weak (fuzzy / last-resort match)",
  "unresolved": "unresolved (no location)",
};

function renderCountryResolutionChart(all, stackLabels) {
  if (_exportFastMode) return;
  const th = getTheme();
  const id = "chart-country-resolution-combined";
  if (!document.getElementById(id)) return;
  const norm = isNormalized(id);
  const perStackBuckets = {};
  const perStackTotal = {};
  stackLabels.forEach(lbl => {
    const rows = all.filter(r => (r._stack || r.stack) === lbl);
    const buckets = {};
    rows.forEach(r => {
      const key = r._country ? r._geo_tier : "unresolved";
      buckets[key] = (buckets[key] || 0) + 1;
    });
    perStackBuckets[lbl] = buckets;
    perStackTotal[lbl] = rows.length || 1;
  });
  const presentKeys = GEO_CONF_ORDER.filter(k => stackLabels.some(lbl => perStackBuckets[lbl][k]));
  if (!presentKeys.length) { destroyChart(id); return; }
  const labels = presentKeys.map(k => GEO_CONF_LABELS[k] || k);
  const datasets = stackLabels.map(lbl => {
    const raw = presentKeys.map(k => perStackBuckets[lbl][k] || 0);
    const n = perStackTotal[lbl];
    return {
      label: `${lbl} (n=${n.toLocaleString()})`,
      data: norm ? raw.map(v => v / n * 100) : raw,
      _raw: raw, _n: n,
      backgroundColor: stackColorForLabel(lbl) + "cc",
      borderColor: stackColorForLabel(lbl),
      borderWidth: 1, borderRadius: 3,
    };
  });
  mkChart(id, "bar", { labels, datasets }, commonOpts({
    indexAxis: "y",
    plugins: {
      legend: { position: "top", labels: { color: th.text } },
      tooltip: { callbacks: { label: ctx => {
        const ds = ctx.dataset;
        const c = ds._raw[ctx.dataIndex];
        return `${ds.label}: ${c.toLocaleString()} (${pct(c / ds._n)} of stack)`;
      } } },
    },
    scales: {
      x: norm
        ? { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid }, title: { display: true, text: "% of stack", color: th.text } }
        : { ticks: { color: th.text }, grid: { color: th.grid }, title: { display: true, text: "Repos", color: th.text } },
      y: { ticks: { color: th.text }, grid: { display: false } },
    },
  }));
  markNormalizable(id);
}

function _ensureCountryStackSelect(selectId, statsId, stackLabels, onChange) {
  const select = document.getElementById(selectId);
  if (!select) return null;
  const want = ["__all__", ...stackLabels].join("|");
  const have = Array.from(select.options).map(o => o.value).join("|");
  if (!select.options.length || want !== have) {
    const prev = select.value;
    const opts = [`<option value="__all__">All stacks</option>`].concat(
      stackLabels.map(l => `<option value="${l}">${l}</option>`)
    );
    select.innerHTML = opts.join("");
    if (prev && (prev === "__all__" || stackLabels.includes(prev))) select.value = prev;
    if (!select.dataset.wired) {
      select.addEventListener("change", onChange);
      select.dataset.wired = "1";
    }
  }
  return select;
}

function renderCountryTransparencyChart(all, stackLabels) {
  if (_exportFastMode) return;
  const th = getTheme();
  const canvasId = "chart-country-transparency";
  const select = _ensureCountryStackSelect(
    "country-transp-stack", "country-transp-stats", stackLabels || [],
    () => renderCountryTransparencyChart(getFilteredRows(), stackLabels)
  );
  const stats = document.getElementById("country-transp-stats");
  const pick = select ? select.value : "__all__";

  let geo = all.filter(r => r._country);
  if (pick && pick !== "__all__") geo = geo.filter(r => (r._stack || r.stack) === pick);
  if (stats) stats.textContent = geo.length ? `${geo.length.toLocaleString()} resolved owners` : "no resolved owners";
  if (!geo.length) { destroyChart(canvasId); return; }

  // Per-country tier split (strong / medium / weak). Ignore `unresolved`:
  // those rows have no country, so they're already excluded by `_country` above.
  const MIN_N = 30;
  const TOP_N = 25;
  const byCountry = new Map();
  for (const r of geo) {
    const c = r._country;
    let row = byCountry.get(c);
    if (!row) { row = { country: c, strong: 0, medium: 0, weak: 0, n: 0 }; byCountry.set(c, row); }
    const tier = r._geo_tier || "weak";
    if (tier === "strong" || tier === "medium" || tier === "weak") row[tier] += 1;
    row.n += 1;
  }
  const countries = [...byCountry.values()]
    .filter(c => c.n >= MIN_N)
    .map(c => ({
      ...c,
      strongPct: c.n ? c.strong / c.n * 100 : 0,
      mediumPct: c.n ? c.medium / c.n * 100 : 0,
      weakPct:   c.n ? c.weak   / c.n * 100 : 0,
    }))
    .sort((a, b) => b.strongPct - a.strongPct)
    .slice(0, TOP_N);

  if (!countries.length) { destroyChart(canvasId); return; }

  mkChart(canvasId, "bar", {
    labels: countries.map(c => c.country),
    datasets: [
      {
        label: "Strong (openly declared)",
        data: countries.map(c => c.strongPct),
        backgroundColor: GEO_CONF_COLORS.strong + "cc",
        borderColor:     GEO_CONF_COLORS.strong,
        borderWidth: 1,
      },
      {
        label: "Medium (region only)",
        data: countries.map(c => c.mediumPct),
        backgroundColor: GEO_CONF_COLORS.medium + "cc",
        borderColor:     GEO_CONF_COLORS.medium,
        borderWidth: 1,
      },
      {
        label: "Weak (inferred — no profile location)",
        data: countries.map(c => c.weakPct),
        backgroundColor: GEO_CONF_COLORS.weak + "cc",
        borderColor:     GEO_CONF_COLORS.weak,
        borderWidth: 1,
      },
    ],
  }, commonOpts({
    indexAxis: "y",
    plugins: {
      legend: { position: "bottom", labels: { color: th.text, font: { size: 11 }, boxWidth: 10 } },
      tooltip: {
        callbacks: {
          label: ctx => {
            const c = countries[ctx.dataIndex];
            const dsKey = ctx.datasetIndex === 0 ? "strong" : ctx.datasetIndex === 1 ? "medium" : "weak";
            const n = c[dsKey];
            const pctV = c[dsKey + "Pct"];
            return `${ctx.dataset.label.split(" (")[0]}: ${n.toLocaleString()} / ${c.n.toLocaleString()}  (${pctV.toFixed(1)}%)`;
          },
          title: items => {
            const c = countries[items[0].dataIndex];
            return `${c.country} · ${c.n.toLocaleString()} resolved owners`;
          },
        },
      },
    },
    scales: {
      x: { stacked: true, min: 0, max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid }, title: { display: true, text: "Share of resolved owners", color: th.text } },
      y: { stacked: true, ticks: { color: th.text }, grid: { display: false } },
    },
  }));
}

function renderCountryTop5StrongChart(all, stackLabels) {
  if (_exportFastMode) return;
  const th = getTheme();
  const canvasId = "chart-country-top5-strong";
  const select = _ensureCountryStackSelect(
    "country-top5-stack", "country-top5-stats", stackLabels || [],
    () => renderCountryTop5StrongChart(getFilteredRows(), stackLabels)
  );
  const stats = document.getElementById("country-top5-stats");
  const pick = select ? select.value : "__all__";

  let geo = all.filter(r => r._country);
  if (pick && pick !== "__all__") geo = geo.filter(r => (r._stack || r.stack) === pick);
  if (!geo.length) {
    if (stats) stats.textContent = "no resolved owners";
    destroyChart(canvasId);
    return;
  }

  const MIN_N = 30;
  const byCountry = new Map();
  for (const r of geo) {
    const c = r._country;
    let row = byCountry.get(c);
    if (!row) { row = { country: c, strong: 0, n: 0 }; byCountry.set(c, row); }
    if ((r._geo_tier || "weak") === "strong") row.strong += 1;
    row.n += 1;
  }
  const countries = [...byCountry.values()]
    .filter(c => c.n >= MIN_N)
    .map(c => ({ ...c, strongPct: c.strong / c.n * 100 }))
    .sort((a, b) => b.strongPct - a.strongPct)
    .slice(0, 5);

  if (stats) {
    const totalResolved = geo.length;
    stats.textContent = countries.length
      ? `${totalResolved.toLocaleString()} resolved owners · ${countries.length} countries shown`
      : `only ${byCountry.size} countries, none met min ${MIN_N} owners`;
  }
  if (!countries.length) { destroyChart(canvasId); return; }

  const color = pick && pick !== "__all__" ? stackColorForLabel(pick) : "#1565C0";
  mkChart(canvasId, "bar", {
    labels: countries.map(c => c.country),
    datasets: [{
      label: "Strong location share",
      data: countries.map(c => c.strongPct),
      _n: countries.map(c => c.n),
      _strong: countries.map(c => c.strong),
      backgroundColor: color + "cc",
      borderColor: color,
      borderWidth: 1,
      borderRadius: 3,
    }],
  }, commonOpts({
    plugins: {
      legend: { display: false },
      tooltip: {
        callbacks: {
          label: ctx => {
            const n = ctx.dataset._n[ctx.dataIndex];
            const s = ctx.dataset._strong[ctx.dataIndex];
            return `Strong: ${s.toLocaleString()} / ${n.toLocaleString()}  (${ctx.parsed.y.toFixed(1)}%)`;
          },
        },
      },
    },
    scales: {
      x: { ticks: { color: th.text }, grid: { display: false } },
      y: { min: 0, max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid }, title: { display: true, text: "Strong-tier share", color: th.text } },
    },
  }));
}

// ── World-map choropleth ──────────────────────────────────────────────────
// Canonical country names in `_country` are short forms (e.g. "United States",
// "DR Congo"). The world-atlas TopoJSON uses slightly different names, so this
// table bridges the ones that differ.
const WORLDMAP_NAME_TO_TOPO = {
  "United States": "United States of America",
  "DR Congo": "Dem. Rep. Congo",
  "Czech Republic": "Czechia",
  "South Sudan": "S. Sudan",
  "Bosnia and Herzegovina": "Bosnia and Herz.",
  "Dominican Republic": "Dominican Rep.",
  "Central African Republic": "Central African Rep.",
  "Equatorial Guinea": "Eq. Guinea",
  "Solomon Islands": "Solomon Is.",
  "Tanzania": "United Republic of Tanzania",
  "Serbia": "Republic of Serbia",
  "Macedonia": "North Macedonia",
  "Swaziland": "eSwatini",
  "East Timor": "Timor-Leste",
  "Ivory Coast": "Côte d'Ivoire",
};
let WORLDMAP_TOPO = null;        // cached TopoJSON features
let WORLDMAP_FETCHING = null;    // in-flight promise

async function loadWorldTopo() {
  if (WORLDMAP_TOPO) return WORLDMAP_TOPO;
  if (WORLDMAP_FETCHING) return WORLDMAP_FETCHING;
  WORLDMAP_FETCHING = (async () => {
    const res = await fetch("https://unpkg.com/world-atlas@2.0.2/countries-110m.json");
    const topo = await res.json();
    const ChartGeo = window.ChartGeo;
    WORLDMAP_TOPO = ChartGeo.topojson.feature(topo, topo.objects.countries).features;
    return WORLDMAP_TOPO;
  })();
  return WORLDMAP_FETCHING;
}

function renderWorldMap(all, stackLabels) {
  if (_exportFastMode) return;
  const canvas = document.getElementById("chart-world-map");
  const select = document.getElementById("worldmap-stack");
  const minInput = document.getElementById("worldmap-min");
  const stats = document.getElementById("worldmap-stats");
  if (!canvas || !select || !window.ChartGeo) return;
  if (!select.options.length || Array.from(select.options).map(o => o.value).join("|") !== stackLabels.join("|")) {
    const prev = select.value;
    select.innerHTML = stackLabels.map(l => `<option value="${l}">${l}</option>`).join("");
    if (stackLabels.includes(prev)) select.value = prev;
    if (!select.dataset.wired) {
      select.addEventListener("change", () => renderWorldMap(getFilteredRows(), stackLabels));
      minInput.addEventListener("input", () => renderWorldMap(getFilteredRows(), stackLabels));
      select.dataset.wired = "1";
    }
  }
  const stack = select.value || stackLabels[0];
  const minRepos = Math.max(1, parseInt(minInput.value, 10) || 1);
  loadWorldTopo().then(features => {
    const th = getTheme();
    const geo = all.filter(r => r._country && (r._stack || r.stack) === stack);
    const counts = {};
    geo.forEach(r => {
      const topoName = WORLDMAP_NAME_TO_TOPO[r._country] || r._country;
      if (!counts[topoName]) counts[topoName] = { n: 0, adopted: 0, country: r._country };
      counts[topoName].n++;
      if (r._adopted) counts[topoName].adopted++;
    });
    let totalCountries = 0, shownCountries = 0;
    const data = features.map(f => {
      const name = f.properties.name;
      const c = counts[name];
      let value = null;
      if (c && c.n >= minRepos) {
        value = c.adopted / c.n * 100;
        shownCountries++;
      }
      if (c) totalCountries++;
      return { feature: f, value };
    });
    if (stats) stats.textContent = `${shownCountries} of ${totalCountries} resolved countries shown (min ${minRepos} repos)`;
    const existing = charts["chart-world-map"];
    if (existing) { existing.destroy(); delete charts["chart-world-map"]; }
    charts["chart-world-map"] = new Chart(canvas.getContext("2d"), {
      type: "choropleth",
      data: {
        labels: features.map(f => f.properties.name),
        datasets: [{
          label: `Adoption rate — ${stack}`,
          data,
          outline: features,
        }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        showOutline: true,
        showGraticule: false,
        plugins: {
          legend: { display: false },
          tooltip: {
            callbacks: {
              label: ctx => {
                const name = ctx.raw.feature.properties.name;
                const c = counts[name];
                if (!c) return `${name}: not in corpus`;
                if (c.n < minRepos) return `${c.country}: ${c.n} repos (below min)`;
                const rate = (c.adopted / c.n * 100).toFixed(1);
                return `${c.country}: ${c.adopted}/${c.n} agentic (${rate}%)`;
              },
            },
          },
        },
        scales: {
          projection: { axis: "x", projection: "equalEarth" },
          color: {
            axis: "x",
            quantize: 7,
            // Perceptually uniform ramp: pale yellow → orange → red → deep purple.
            // 7-stop interpolation gives very distinct color buckets so 10% vs 70%
            // are obvious at a glance.
            interpolate: v => {
              const stops = [
                [255, 247, 188], // 0%   pale yellow
                [254, 227, 145], // 17%
                [254, 196,  79], // 33%  orange
                [254, 153,  41], // 50%
                [236,  112,  20], // 67%  deep orange
                [204,   76,   2], // 83%  red-brown
                [140,   45,   4], // 100% dark brown-red
              ];
              const t = Math.max(0, Math.min(1, v));
              const idx = t * (stops.length - 1);
              const lo = Math.floor(idx);
              const hi = Math.min(stops.length - 1, lo + 1);
              const f = idx - lo;
              const r = Math.round(stops[lo][0] + (stops[hi][0] - stops[lo][0]) * f);
              const g = Math.round(stops[lo][1] + (stops[hi][1] - stops[lo][1]) * f);
              const b = Math.round(stops[lo][2] + (stops[hi][2] - stops[lo][2]) * f);
              return `rgb(${r},${g},${b})`;
            },
            missing: th.grid || "#e8e8e8",
            legend: { position: "bottom-right", align: "bottom", length: 200, width: 12 },
          },
        },
      },
    });
  }).catch(err => {
    console.warn("world-map load failed", err);
    if (stats) stats.textContent = "map failed to load";
  });
}

async function renderGeography() {
  const all = getFilteredRows();
  const stackLabels = [...new Set(all.map(r => r._stack || r.stack))];
  const th = getTheme();
  const geo = all.filter(r => r._country);
  const setProgress = () => {};  // No-op: loader shows animated dots only.
  const TOTAL = 12;

  // World map — choropleth, one stack at a time
  renderWorldMap(all, stackLabels);
  setProgress(1, TOTAL); await yieldToBrowser();

  // Country resolution (data-quality panel) — how many owner locations parsed, at what confidence
  renderCountryResolutionChart(all, stackLabels);
  setProgress(2, TOTAL); await yieldToBrowser();

  // Country location transparency — per country, share of owners resolved via strong evidence
  renderCountryTransparencyChart(all, stackLabels);
  setProgress(3, TOTAL); await yieldToBrowser();
  renderCountryTop5StrongChart(all, stackLabels);
  setProgress(4, TOTAL); await yieldToBrowser();

  // World regions — horizontal grouped bars, ranked by combined adoption rate
  const candidateRegions = REGION_ORDER.filter(r => geo.some(row => row._region === r));
  const perRegion = candidateRegions.map(reg => {
    const perStack = stackLabels.map(lbl => {
      const g = geo.filter(r => (r._stack || r.stack) === lbl && r._region === reg);
      return { lbl, n: g.length, rate: g.length ? g.filter(r => r._adopted).length / g.length * 100 : null };
    });
    const totalN = perStack.reduce((s, p) => s + p.n, 0);
    const totalK = perStack.reduce((s, p) => s + (p.n ? (p.rate / 100) * p.n : 0), 0);
    return { reg, perStack, combined: totalN ? totalK / totalN * 100 : 0, totalN };
  }).sort((a, b) => b.combined - a.combined);
  if (perRegion.length) {
    const sortedRegions = perRegion.map(r => r.reg);
    const regionDatasets = stackLabels.map(lbl => ({
      label: lbl,
      data: perRegion.map(r => {
        const ps = r.perStack.find(p => p.lbl === lbl);
        return ps && ps.n ? ps.rate : null;
      }),
      _n: perRegion.map(r => (r.perStack.find(p => p.lbl === lbl) || { n: 0 }).n),
      backgroundColor: stackColorForLabel(lbl) + "cc",
      borderColor: stackColorForLabel(lbl), borderWidth: 1, borderRadius: 3,
    }));
    mkChart("chart-world-regions", "bar", { labels: sortedRegions, datasets: regionDatasets },
      commonOpts({
        indexAxis: "y",
        plugins: {
          legend: { position: "bottom", labels: { color: th.text, font: { size: 11 }, boxWidth: 10 } },
          tooltip: { callbacks: { label: ctx => {
            const n = ctx.dataset._n[ctx.dataIndex] || 0;
            const v = ctx.parsed.x;
            return v == null ? `${ctx.dataset.label}: n=0` : `${ctx.dataset.label}: ${v.toFixed(1)}%  (n=${n.toLocaleString()})`;
          } } },
        },
        scales: {
          x: { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid }, title: { display: true, text: "Adoption rate", color: th.text } },
          y: { ticks: { color: th.text }, grid: { display: false } },
        },
      }));
  }
  setProgress(5, TOTAL); await yieldToBrowser();

  // Top/bottom countries per stack
  buildCompareSlots("compare-countries-stacks", stackLabels, (id, lbl) => {
    const rows = geo.filter(r => (r._stack || r.stack) === lbl);
    const countryCounts = {};
    rows.forEach(r => {
      if (!countryCounts[r._country]) countryCounts[r._country] = { n: 0, adopted: 0 };
      countryCounts[r._country].n++;
      if (r._adopted) countryCounts[r._country].adopted++;
    });
    const stats = Object.entries(countryCounts)
      .filter(([, v]) => v.n >= filters.minCountry)
      .map(([c, v]) => ({ c, rate: v.adopted / v.n * 100 }))
      .sort((a, b) => b.rate - a.rate);
    if (!stats.length) return;
    const topN = stats.slice(0, filters.topCountries).reverse();
    mkChart(id, "bar", {
      labels: topN.map(s => s.c),
      datasets: [{ label: "Adoption Rate", data: topN.map(s => s.rate),
        backgroundColor: stackColorForLabel(lbl) + "cc", borderColor: stackColorForLabel(lbl), borderWidth: 1, borderRadius: 3 }],
    }, commonOpts({ indexAxis: "y",
      plugins: { legend: { display: false } },
      scales: { x: { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid } }, y: { ticks: { color: th.text }, grid: { display: false } } } }));
  });
  setProgress(6, TOTAL); await yieldToBrowser();

  // Income group — bar suppressed when bucket sample < MIN_INCOME_SAMPLE
  const incomeDatasets = stackLabels.map(lbl => {
    const rows = geo.filter(r => (r._stack || r.stack) === lbl && r._income);
    const ns = INCOME_ORDER.map(ig => rows.filter(r => r._income === ig).length);
    const data = INCOME_ORDER.map((ig, i) => {
      if (ns[i] < MIN_INCOME_SAMPLE) return null;
      const g = rows.filter(r => r._income === ig);
      return g.length ? g.filter(r => r._adopted).length / g.length * 100 : null;
    });
    return {
      label: lbl,
      data,
      _n: ns,
      backgroundColor: stackColorForLabel(lbl) + "cc",
      borderColor: stackColorForLabel(lbl), borderWidth: 1, borderRadius: 3,
    };
  });
  if (geo.some(r => r._income)) {
    mkChart("chart-income-group", "bar", { labels: INCOME_ORDER.map(k => INCOME_LABELS[k]), datasets: incomeDatasets },
      commonOpts({
        plugins: {
          legend: { labels: { color: th.text, font: { size: 11 } } },
          tooltip: { callbacks: { label: ctx => {
            const n = ctx.dataset._n[ctx.dataIndex] || 0;
            const v = ctx.parsed.y;
            if (v == null) {
              if (n === 0) return `${ctx.dataset.label}: no repos in this bucket`;
              return `${ctx.dataset.label}: hidden — n=${n} below floor of ${MIN_INCOME_SAMPLE}`;
            }
            return `${ctx.dataset.label}: ${v.toFixed(1)}%  (n=${n.toLocaleString()})`;
          } } },
        },
        scales: { x: { ticks: { color: th.text }, grid: { color: th.grid } }, y: { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid } } },
      }));
  }
  setProgress(7, TOTAL); await yieldToBrowser();

  // Pricing by income per stack — with sample-size floor
  buildCompareSlots("compare-pricing-income-stacks", stackLabels, (id, lbl) => {
    const rows = geo.filter(r => (r._stack || r.stack) === lbl && r._income);
    if (!rows.length) return;
    const labels = INCOME_ORDER.map(k => INCOME_LABELS[k]);
    const totalNs    = INCOME_ORDER.map(ig => rows.filter(r => r._income === ig).length);
    const agenticNs  = INCOME_ORDER.map(ig => rows.filter(r => r._income === ig && r._lbl === "agentic").length);
    const adoptRates = INCOME_ORDER.map((ig, i) => {
      if (totalNs[i] < MIN_INCOME_SAMPLE) return null;
      const g = rows.filter(r => r._income === ig);
      return g.length ? g.filter(r => r._adopted).length / g.length * 100 : null;
    });
    const paidPcts = INCOME_ORDER.map((ig, i) => {
      if (agenticNs[i] < MIN_INCOME_SAMPLE) return null;
      const ag = rows.filter(r => r._income === ig && r._lbl === "agentic");
      return ag.filter(r => r._agents.some(a => classifyPricing(a) === "paid")).length / ag.length * 100;
    });
    const freePcts = INCOME_ORDER.map((ig, i) => {
      if (agenticNs[i] < MIN_INCOME_SAMPLE) return null;
      const ag = rows.filter(r => r._income === ig && r._lbl === "agentic");
      return ag.filter(r => r._agents.some(a => classifyPricing(a) === "free")).length / ag.length * 100;
    });

    // ── Drill data per bucket (stack-specific) ──────────────────────────────
    // Adoption bar → countries in the bucket
    const countryByBucket = INCOME_ORDER.map(ig => {
      const bag = rows.filter(r => r._income === ig);
      const byCtry = {};
      bag.forEach(r => {
        const c = r._country || "(unknown)";
        if (!byCtry[c]) byCtry[c] = { country: c, n: 0, adopted: 0 };
        byCtry[c].n++;
        if (r._adopted) byCtry[c].adopted++;
      });
      return Object.values(byCtry)
        .map(x => Object.assign(x, { rate: x.n ? x.adopted / x.n * 100 : 0 }))
        .sort((a, b) => b.n - a.n);
    });
    // Paid/Free lines → agent-level rollup within agentic repos in the bucket
    const toolRollup = (pricingClass) => INCOME_ORDER.map(ig => {
      const ag = rows.filter(r => r._income === ig && r._lbl === "agentic");
      const agenticN = ag.length;
      const byAgent = {};
      ag.forEach(r => {
        (r._agents || []).forEach(a => {
          if (classifyPricing(a) !== pricingClass) return;
          if (!byAgent[a]) byAgent[a] = { agent: a, repos: 0 };
          byAgent[a].repos++;
        });
      });
      return Object.values(byAgent)
        .map(x => Object.assign(x, { pct: agenticN ? x.repos / agenticN * 100 : 0 }))
        .sort((a, b) => b.repos - a.repos);
    });
    const paidByBucket = toolRollup("paid");
    const freeByBucket = toolRollup("free");

    const bucketLbl = i => INCOME_LABELS[INCOME_ORDER[i]];
    const mkCountriesTitle = i => `${lbl} · ${bucketLbl(i)} — Countries in this income bucket`;
    const mkCountriesSub   = i => `${totalNs[i].toLocaleString()} repos · ${countryByBucket[i].length.toLocaleString()} countries`;
    const mkPaidTitle = i => `${lbl} · ${bucketLbl(i)} — Paid tools in use`;
    const mkPaidSub   = i => `${paidByBucket[i].length.toLocaleString()} paid tools across ${agenticNs[i].toLocaleString()} agentic repos`;
    const mkFreeTitle = i => `${lbl} · ${bucketLbl(i)} — Free / accessible tools in use`;
    const mkFreeSub   = i => `${freeByBucket[i].length.toLocaleString()} free tools across ${agenticNs[i].toLocaleString()} agentic repos`;

    mkChart(id, "bar", {
      labels,
      datasets: [
        { label: "Adoption Rate", data: adoptRates, _n: totalNs, backgroundColor: "#1565C0cc", borderRadius: 3, order: 2,
          _drillRows: countryByBucket, _drillTitle: mkCountriesTitle, _drillSubtitle: mkCountriesSub,
          _drillBody: (host, rws, ctx) => renderCountriesInBucketBody(host, rws, { stack: lbl }) },
        { label: "Paid Tools %",  data: paidPcts,   _n: agenticNs, type: "line", borderColor: "#E53935", backgroundColor: "transparent", pointRadius: 4, borderWidth: 2, order: 1, spanGaps: false,
          _drillRows: paidByBucket, _drillTitle: mkPaidTitle, _drillSubtitle: mkPaidSub,
          _drillBody: (host, rws) => renderPricingToolsBody(host, rws, { stack: lbl, pricing: "paid" }) },
        { label: "Free Tools %",  data: freePcts,   _n: agenticNs, type: "line", borderColor: "#43A047", backgroundColor: "transparent", pointRadius: 4, borderWidth: 2, order: 1, spanGaps: false,
          _drillRows: freeByBucket, _drillTitle: mkFreeTitle, _drillSubtitle: mkFreeSub,
          _drillBody: (host, rws) => renderPricingToolsBody(host, rws, { stack: lbl, pricing: "free" }) },
      ],
    }, commonOpts({
      plugins: {
        legend: { labels: { color: th.text, font: { size: 11 } } },
        tooltip: { mode: "index", intersect: false, callbacks: { label: ctx => {
          const n = ctx.dataset._n[ctx.dataIndex] || 0;
          const v = ctx.parsed.y;
          if (v == null) {
            if (n === 0) return `${ctx.dataset.label}: no repos in this bucket`;
            if (ctx.dataset.label === "Adoption Rate") return `${ctx.dataset.label}: hidden — n=${n} below floor of ${MIN_INCOME_SAMPLE}`;
            return `${ctx.dataset.label}: insufficient agentic sample (n=${n}, floor ${MIN_INCOME_SAMPLE})`;
          }
          return `${ctx.dataset.label}: ${v.toFixed(1)}%  (n=${n.toLocaleString()})`;
        } } },
      },
      scales: {
        x: { ticks: { color: th.text }, grid: { color: th.grid } },
        y: { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid } },
      },
    }));
  });
  setProgress(8, TOTAL); await yieldToBrowser();

  // MENA countries — per stack. UNION mode: each slot shows only the MENA
  // countries that hit the per-stack sample floor FOR THAT STACK. Labels may
  // differ across slots; this trades apples-to-apples for coverage.
  const menaPerStack = {};
  stackLabels.forEach(lbl => {
    const counts = {};
    geo.forEach(r => {
      if (!r._is_mena) return;
      if ((r._stack || r.stack) !== lbl) return;
      if (!counts[r._country]) counts[r._country] = { n: 0, adopted: 0 };
      counts[r._country].n++;
      if (r._adopted) counts[r._country].adopted++;
    });
    menaPerStack[lbl] = counts;
  });
  buildCompareSlots("compare-mena-countries-stacks", stackLabels, (id, lbl) => {
    const counts = menaPerStack[lbl] || {};
    const menaStats = Object.entries(counts)
      .filter(([, v]) => v.n >= filters.menaMin)
      .map(([c, v]) => ({ c, rate: v.n ? v.adopted / v.n * 100 : null, n: v.n, adopted: v.adopted }))
      .sort((a, b) => (a.rate ?? -1) - (b.rate ?? -1));
    if (!menaStats.length) {
      destroyChart(id);
      const el = document.getElementById(id);
      if (el && el.parentNode) {
        const p = document.createElement("p");
        p.className = "muted";
        p.style.cssText = "text-align:center;padding:1rem;font-size:.85rem";
        p.textContent = `No MENA countries hit the min ${filters.menaMin} repos in ${lbl}. Lower the "MENA min repos" slider in the sidebar.`;
        el.parentNode.replaceChild(p, el);
      }
      return;
    }
    mkChart(id, "bar", {
      labels: menaStats.map(s => s.c),
      datasets: [{ label: "Adoption Rate", data: menaStats.map(s => s.rate),
        backgroundColor: stackColorForLabel(lbl) + "cc", borderColor: stackColorForLabel(lbl), borderWidth: 1, borderRadius: 3 }],
    }, commonOpts({ indexAxis: "y",
      plugins: { legend: { display: false },
        title: { display: true, color: th.text, font: { size: 11, weight: "normal" }, text: `${menaStats.length} MENA countries in ${lbl} · min ${filters.menaMin} repos` },
        tooltip: { callbacks: { label: ctx => {
          const s = menaStats[ctx.dataIndex];
          return s.rate == null ? `no data in this stack` : `Rate: ${s.rate.toFixed(1)}% · n=${s.n}`;
        } } } },
      scales: {
        x: { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid } },
        y: { ticks: { color: th.text, autoSkip: false, font: { size: 10 } }, grid: { display: false } },
      },
    }));
  }, { tall: true });
  setProgress(9, TOTAL); await yieldToBrowser();

  // Country × Month cohort — per stack, rendered as sparkline small-multiples
  buildCompareSlots("compare-country-heatmap", stackLabels, (id, lbl) => {
    renderCountryMonthSparks(id, geo, lbl);
  }, { html: true, tall: true });
  setProgress(10, TOTAL); await yieldToBrowser();

  // Country Adoption Rate Trend — per-country compare slots (pick stack + country)
  renderCountryTrendSlots(geo, stackLabels);
  setProgress(11, TOTAL); await yieldToBrowser();

  // Cumulative (combined across all stacks — one chart)
  const geoWithDate = geo.filter(r => r._month);
  if (geoWithDate.length) {
    const topN = filters.cumulN;
    // H3: timeline scoped to committing cohort — repos with a reliable
    // adoption date (AI-authored commits). Latent adopters are excluded.
    const agentic = geoWithDate.filter(r => r._commit_adoption === "agentic" && inScanWindow(r));
    const ctryFreq = {};
    agentic.forEach(r => { ctryFreq[r._country] = (ctryFreq[r._country] || 0) + 1; });
    const topCtries = Object.entries(ctryFreq)
      .filter(([, n]) => n >= filters.minCountry)
      .sort((a, b) => b[1] - a[1]).slice(0, topN).map(([c]) => c);
    const months = [...new Set(agentic.map(r => r._month))].sort();
    const cumDatasets = topCtries.map((c, i) => {
      let cum = 0;
      return {
        label: c,
        data: months.map(m => { cum += agentic.filter(r => r._country === c && r._month === m).length; return cum; }),
        borderColor: PALETTE[i % PALETTE.length],
        backgroundColor: "transparent",
        pointRadius: 2, borderWidth: 2, tension: 0.3,
      };
    });
    mkChart("chart-country-cumulative", "line", { labels: months, datasets: cumDatasets },
      commonOpts({ scales: { x: { ticks: { color: th.text, maxTicksLimit: 12 }, grid: { color: th.grid } }, y: { ticks: { color: th.text }, grid: { color: th.grid } } } }));
  }
  await yieldToBrowser();

  // Country × primary agent matrix — per stack
  renderCountryAgentMatrix(geo, stackLabels);
  setProgress(12, TOTAL);
}

function renderCountryTrendSlots(geo, stackLabels) {
  if (_exportFastMode) return;
  const th = getTheme();
  // Build "Stack · Country" combo labels, limited to top N by repo count per stack.
  const perStackTop = {};
  stackLabels.forEach(lbl => {
    const srows = geo.filter(r => (r._stack || r.stack) === lbl && r._month);
    const freq = {};
    srows.forEach(r => { freq[r._country] = (freq[r._country] || 0) + 1; });
    perStackTop[lbl] = Object.entries(freq)
      .filter(([, n]) => n >= filters.minCountry)
      .sort((a, b) => b[1] - a[1])
      .slice(0, filters.bumpN).map(([c]) => c);
  });
  const combos = [];
  stackLabels.forEach(lbl => perStackTop[lbl].forEach(c => combos.push(`${lbl} · ${c}`)));
  if (!combos.length) return;

  buildCompareSlots("compare-country-bump-stacks", combos, (id, combo) => {
    const sep = combo.indexOf(" · ");
    const lbl = combo.slice(0, sep);
    const country = combo.slice(sep + 3);
    const srows = geo.filter(r => (r._stack || r.stack) === lbl && r._country === country && r._month);
    if (!srows.length) { destroyChart(id); return; }
    const months = [...new Set(geo.filter(r => (r._stack || r.stack) === lbl && r._month).map(r => r._month))].sort();
    const cells = months.map(m => {
      const g = srows.filter(r => r._month === m);
      return { n: g.length, k: g.filter(r => r._adopted).length };
    });
    const WINDOW = 3;
    const rolled = cells.map((_, i) => {
      let n = 0, k = 0;
      for (let j = Math.max(0, i - (WINDOW - 1)); j <= i; j++) { n += cells[j].n; k += cells[j].k; }
      return n >= 5 ? { rate: k / n * 100, n } : { rate: null, n };
    });
    const color = stackColorForLabel(lbl);
    mkChart(id, "line", {
      labels: months,
      datasets: [{
        label: country,
        data: rolled.map(r => r.rate),
        _n: rolled.map(r => r.n),
        borderColor: color,
        backgroundColor: color + "33",
        pointRadius: 2,
        pointHoverRadius: 5,
        borderWidth: 2.5,
        tension: 0.4,
        fill: true,
        spanGaps: true,
      }],
    }, commonOpts({
      interaction: { mode: "nearest", axis: "x", intersect: false },
      plugins: {
        legend: { display: false },
        title: { display: true, color: th.text, font: { size: 12, weight: "normal" },
          text: `${lbl} · ${country} — total repos: ${srows.length.toLocaleString()}, agentic: ${srows.filter(r => r._adopted).length.toLocaleString()}` },
        tooltip: { callbacks: { label: ctx => {
          const n = ctx.dataset._n[ctx.dataIndex];
          const v = ctx.parsed.y;
          return v == null ? "insufficient data" : `${v.toFixed(1)}%  (n=${n})`;
        } } },
      },
      scales: {
        x: { ticks: { color: th.text, maxTicksLimit: 12 }, grid: { color: th.grid }, title: { display: true, text: "Repo creation month", color: th.text } },
        y: { min: 0, max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid }, title: { display: true, text: "Adoption rate (3-mo rolling)", color: th.text } },
      },
    }));
  }, { tall: true, label: "Stack · Country" });
}

function renderCountryMonthSparks(slotId, geo, lbl) {
  if (_exportFastMode) return;
  const host = document.getElementById(slotId);
  if (!host) return;
  const th = getTheme();
  const rows = geo.filter(r => (r._stack || r.stack) === lbl && r._month);
  if (!rows.length) { host.innerHTML = '<p class="muted">No month data for this stack.</p>'; return; }
  const topN = filters.heatmapN;
  const ctryFreq = {};
  rows.forEach(r => { ctryFreq[r._country] = (ctryFreq[r._country] || 0) + 1; });
  const topCtries = Object.entries(ctryFreq).sort((a, b) => b[1] - a[1]).slice(0, topN).map(([c]) => c);
  const months = [...new Set(rows.map(r => r._month))].sort();
  if (!topCtries.length || !months.length) { host.innerHTML = '<p class="muted">Not enough data.</p>'; return; }

  // Per country: monthly {n, k}; then 3-month rolling adoption rate
  const WINDOW = 3;
  const grid = document.createElement("div");
  grid.className = "compare-spark-grid";
  topCtries.forEach((country, idx) => {
    const cells = months.map(m => {
      const g = rows.filter(r => r._country === country && r._month === m);
      return { n: g.length, k: g.filter(r => r._adopted).length };
    });
    const series = cells.map((_, i) => {
      let n = 0, k = 0;
      for (let j = Math.max(0, i - (WINDOW - 1)); j <= i; j++) { n += cells[j].n; k += cells[j].k; }
      return n >= 5 ? k / n * 100 : null;
    });
    const latest = [...series].reverse().find(v => v != null);
    const latestLabel = latest == null ? "—" : latest.toFixed(0) + "%";
    const overallN = cells.reduce((s, c) => s + c.n, 0);
    const overallK = cells.reduce((s, c) => s + c.k, 0);
    const overallRate = overallN ? overallK / overallN * 100 : null;

    const card = document.createElement("div");
    card.className = "compare-spark-card";
    const canvasId = `${slotId}-spark-${idx}`;
    card.innerHTML = `
      <div class="compare-spark-header">
        <span class="compare-spark-country">${country}</span>
        <span class="compare-spark-latest" style="color:${stackColorForLabel(lbl)}">${latestLabel}</span>
      </div>
      <div class="compare-spark-canvas-wrap"><canvas id="${canvasId}"></canvas></div>
      <div class="compare-spark-sub">
        <span>n=${overallN.toLocaleString()}</span>
        <span>overall ${overallRate == null ? "—" : overallRate.toFixed(0) + "%"}</span>
      </div>
    `;
    grid.appendChild(card);

    // Chart.js sparkline
    requestAnimationFrame(() => {
      mkChart(canvasId, "line", {
        labels: months,
        datasets: [{
          label: country,
          data: series,
          _n: cells.map(c => c.n),
          borderColor: stackColorForLabel(lbl),
          backgroundColor: stackColorForLabel(lbl) + "22",
          pointRadius: 0,
          borderWidth: 2,
          tension: 0.35,
          fill: true,
          spanGaps: true,
        }],
      }, commonOpts({
        plugins: {
          legend: { display: false },
          tooltip: { mode: "index", intersect: false, callbacks: {
            label: ctx => {
              const n = ctx.dataset._n[ctx.dataIndex] || 0;
              const v = ctx.parsed.y;
              return v == null ? `${months[ctx.dataIndex]} · insufficient` : `${months[ctx.dataIndex]} · ${v.toFixed(0)}% (n=${n})`;
            },
            title: () => "",
          } },
        },
        scales: {
          x: { display: false },
          y: { display: false, min: 0, max: 100 },
        },
      }));
    });
  });
  host.innerHTML = "";
  host.appendChild(grid);
}

function renderCountryAgentMatrix(geo, stackLabels) {
  if (_exportFastMode) return;
  const th = getTheme();
  buildCompareSlots("compare-country-agent-matrix", stackLabels, (id, lbl) => {
    const rows = geo.filter(r => (r._stack || r.stack) === lbl && r._primary_agent);
    if (!rows.length) { destroyChart(id); return; }
    const ctryCounts = {};
    rows.forEach(r => { ctryCounts[r._country] = (ctryCounts[r._country] || 0) + 1; });
    const topCtries = Object.entries(ctryCounts)
      .filter(([, n]) => n >= Math.max(3, filters.minCountry))
      .sort((a, b) => b[1] - a[1]).slice(0, 12).map(([c]) => c);
    if (!topCtries.length) { destroyChart(id); return; }
    const agentCounts = {};
    rows.forEach(r => { if (topCtries.includes(r._country)) agentCounts[r._primary_agent] = (agentCounts[r._primary_agent] || 0) + 1; });
    const topAgents = Object.entries(agentCounts).sort((a, b) => b[1] - a[1]).slice(0, 8).map(([a]) => a);
    // Per country: count per agent, plus "Other" bucket for any agent outside top set.
    const perCtry = {};
    topCtries.forEach(c => {
      const bucket = {};
      topAgents.forEach(a => bucket[a] = 0);
      bucket._other = 0;
      perCtry[c] = { bucket, n: 0 };
    });
    rows.forEach(r => {
      if (!perCtry[r._country]) return;
      const b = perCtry[r._country];
      b.n++;
      if (topAgents.includes(r._primary_agent)) b.bucket[r._primary_agent]++;
      else b.bucket._other++;
    });
    // Rank countries by their leader share (so dominant leaders bubble to the top).
    topCtries.sort((a, b) => {
      const aLead = Math.max(...topAgents.map(ag => perCtry[a].bucket[ag])) / perCtry[a].n;
      const bLead = Math.max(...topAgents.map(ag => perCtry[b].bucket[ag])) / perCtry[b].n;
      return bLead - aLead;
    });
    const series = [...topAgents, "_other"];
    const seriesLabels = [...topAgents, "Other"];
    const datasets = series.map((ag, i) => ({
      label: seriesLabels[i],
      data: topCtries.map(c => {
        const b = perCtry[c];
        return b.n ? b.bucket[ag] / b.n * 100 : 0;
      }),
      _raw: topCtries.map(c => perCtry[c].bucket[ag]),
      _n: topCtries.map(c => perCtry[c].n),
      backgroundColor: (ag === "_other" ? "#9E9E9E" : PALETTE[i % PALETTE.length]) + "cc",
      borderWidth: 0, borderRadius: 2,
    }));
    mkChart(id, "bar", { labels: topCtries, datasets }, commonOpts({
      indexAxis: "y",
      plugins: {
        legend: { position: "bottom", labels: { color: th.text, font: { size: 11 }, boxWidth: 10 } },
        tooltip: { mode: "index", intersect: false, callbacks: {
          label: ctx => {
            const raw = ctx.dataset._raw[ctx.dataIndex] || 0;
            const n = ctx.dataset._n[ctx.dataIndex] || 0;
            const pct = ctx.parsed.x;
            return `${ctx.dataset.label}: ${raw.toLocaleString()} / ${n.toLocaleString()} (${pct.toFixed(1)}%)`;
          },
        } },
      },
      scales: {
        x: { stacked: true, max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid }, title: { display: true, text: "Share of country's primary-agent mix", color: th.text } },
        y: { stacked: true, ticks: { color: th.text }, grid: { display: false } },
      },
    }));
  }, { tall: true });
}

// ══════════════════════════════════════════════════════════════════════════════
// TAB 4: TIME SERIES
// ══════════════════════════════════════════════════════════════════════════════
async function renderTimeSeries() {
  const all = getFilteredRows();
  const stackLabels = [...new Set(all.map(r => r._stack || r.stack))];
  const th = getTheme();
  const dated = all.filter(r => r._month);
  if (!dated.length) return;
  const setProgress = () => {};  // No-op: loader shows animated dots only.
  const TOTAL = 14;

  // Adoption rate by month (line)
  const months = [...new Set(dated.map(r => r._month))].sort();
  const tsDatasets = stackLabels.map(lbl => {
    return {
      label: lbl,
      data: months.map(m => {
        const g = dated.filter(r => (r._stack || r.stack) === lbl && r._month === m);
        if (g.length < 5) return null;
        return g.filter(r => r._adopted).length / g.length * 100;
      }),
      borderColor: stackColorForLabel(lbl),
      backgroundColor: stackColorForLabel(lbl) + "33",
      pointRadius: 3, borderWidth: 2, tension: 0.3, spanGaps: true,
    };
  });
  mkChart("chart-time-series", "line", { labels: months, datasets: tsDatasets },
    commonOpts({ scales: { x: { ticks: { color: th.text, maxTicksLimit: 12 }, grid: { color: th.grid } }, y: { ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid } } } }));
  setProgress(1, TOTAL); await yieldToBrowser();

  // Stacked area per stack (true filled area chart)
  buildCompareSlots("compare-stacked-area-stacks", stackLabels, (id, lbl) => {
    const rows = dated.filter(r => (r._stack || r.stack) === lbl);
    if (!rows.length) return;
    const ms = [...new Set(rows.map(r => r._month))].sort();
    const SEGS = [
      { k: "pervasive",  l: "Pervasive",  v: m => rows.filter(r => r._month === m && r._level === "pervasive").length },
      { k: "consistent", l: "Consistent", v: m => rows.filter(r => r._month === m && r._level === "consistent").length },
      { k: "limited",    l: "Limited",    v: m => rows.filter(r => r._month === m && r._level === "limited").length },
      { k: "latent",     l: "Latent",     v: m => rows.filter(r => r._month === m && r._level === "latent").length },
      { k: "none",       l: "No AI",      v: m => rows.filter(r => r._month === m && r._lbl === "none").length },
    ];
    const rawPerMonth = SEGS.map(s => ms.map(m => s.v(m)));
    const totals = ms.map((_, i) => rawPerMonth.reduce((acc, row) => acc + row[i], 0));
    const norm = isNormalized(id);
    const datasets = SEGS.map((s, i) => ({
      label: s.l,
      data: rawPerMonth[i].map((v, j) => norm ? (totals[j] ? v / totals[j] * 100 : 0) : v),
      _raw: rawPerMonth[i],
      borderColor: ADOPTION_DEPTH_COLORS[s.k],
      backgroundColor: ADOPTION_DEPTH_COLORS[s.k] + "aa",
      pointRadius: 0, borderWidth: 1.2, tension: 0.35, fill: true,
    }));
    mkChart(id, "line", { labels: ms, datasets }, commonOpts({
      plugins: {
        legend: { position: "bottom", labels: { color: th.text, font: { size: 11 }, boxWidth: 10 } },
        tooltip: { mode: "index", intersect: false, callbacks: {
          label: ctx => {
            const raw = ctx.dataset._raw ? ctx.dataset._raw[ctx.dataIndex] : ctx.parsed.y;
            const total = totals[ctx.dataIndex] || 0;
            const pct = total ? (raw / total * 100) : 0;
            return `${ctx.dataset.label}: ${raw.toLocaleString()} (${pct.toFixed(1)}%)`;
          },
        } },
      },
      scales: {
        x: { stacked: false, ticks: { color: th.text, maxTicksLimit: 10 }, grid: { color: th.grid } },
        y: { stacked: true, ticks: { color: th.text, callback: v => norm ? v + "%" : v }, grid: { color: th.grid }, max: norm ? 100 : undefined },
      },
    }));
    markNormalizable(id);
  }, { tall: true });
  setProgress(2, TOTAL); await yieldToBrowser();

  // First signal recency per stack (replaces created-at based timing, which is identical to first_signal_at in this dataset)
  const recencyRows = all.filter(r => r._lbl === "agentic" && r._first_signal_days_ago != null);
  if (recencyRows.length) {
    const BUCKET_COLORS = { "≤7d":"#1565C0cc","8–30d":"#42A5F5cc","31–90d":"#66BB6Acc","91–180d":"#FFB74Dcc","180d+":"#9E9E9Ecc" };
    mkChart("chart-adoption-timing", "bar", {
      labels: stackLabels,
      datasets: RECENCY_ORDER.map(b => ({
        label: b,
        data: stackLabels.map(lbl => {
          const g = recencyRows.filter(r => (r._stack || r.stack) === lbl);
          return g.length ? g.filter(r => recencyBucket(r._first_signal_days_ago) === b).length / g.length * 100 : 0;
        }),
        backgroundColor: BUCKET_COLORS[b], borderRadius: 2,
      })),
    }, commonOpts({ scales: { x: { stacked: true, ticks: { color: th.text }, grid: { color: th.grid } }, y: { stacked: true, max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid } } } }));
  } else {
    destroyChart("chart-adoption-timing");
  }
  setProgress(3, TOTAL); await yieldToBrowser();

  // Days-since-first-signal density per stack (clipped to 365d)
  buildCompareSlots("compare-days-hist-stacks", stackLabels, (id, lbl) => {
    const rows = all.filter(r => (r._stack || r.stack) === lbl && r._lbl === "agentic" && r._first_signal_days_ago != null);
    if (!rows.length) return;
    const vals = rows.map(r => Math.min(365, r._first_signal_days_ago)).filter(v => !isNaN(v) && v >= 0);
    if (!vals.length) return;
    const bins = 36; const binSize = 365 / bins;
    const counts = new Array(bins).fill(0);
    vals.forEach(v => { const bi = Math.min(bins - 1, Math.floor(v / binSize)); counts[bi]++; });
    const total = vals.length;
    const norm = isNormalized(id);
    const labels = Array.from({ length: bins }, (_, i) => Math.round(i * binSize) + "d");
    const color = stackColorForLabel(lbl);
    const data = norm ? counts.map(c => c / total * 100) : counts;
    mkChart(id, "line", {
      labels,
      datasets: [{
        label: lbl,
        data,
        _raw: counts,
        borderColor: color,
        backgroundColor: color + "33",
        pointRadius: 0, borderWidth: 2, tension: 0.4, fill: true,
      }],
    }, commonOpts({
      plugins: {
        legend: { display: false },
        tooltip: { callbacks: { label: ctx => {
          const raw = counts[ctx.dataIndex] || 0;
          const pct = total ? (raw / total * 100) : 0;
          return `${raw.toLocaleString()} repos (${pct.toFixed(1)}%)`;
        } } },
      },
      scales: {
        x: { ticks: { color: th.text, maxTicksLimit: 10 }, grid: { color: th.grid } },
        y: { ticks: { color: th.text, callback: v => norm ? v + "%" : v }, grid: { color: th.grid }, beginAtZero: true },
      },
    }));
    markNormalizable(id);
  });
  setProgress(4, TOTAL); await yieldToBrowser();

  renderAgentEmergenceChart(all);
  setProgress(5, TOTAL); await yieldToBrowser();
  renderRecencyDepthChart(all, stackLabels);
  setProgress(6, TOTAL); await yieldToBrowser();
  renderMonthlyNewAdoptersChart(all, stackLabels);
  setProgress(7, TOTAL); await yieldToBrowser();
  renderCumulativeAdoptersChart(all, stackLabels);
  setProgress(8, TOTAL); await yieldToBrowser();
  renderAdoptionMomentumChart(all, stackLabels);
  setProgress(9, TOTAL); await yieldToBrowser();
  renderAgeDelayHistogram(all, stackLabels);
  setProgress(10, TOTAL); await yieldToBrowser();
  renderRetrofitVsGreenfieldChart(all, stackLabels);
  setProgress(11, TOTAL); await yieldToBrowser();
  renderAuthoredDepthChart(all, stackLabels);
  setProgress(12, TOTAL); await yieldToBrowser();
  renderTopCountriesTimelineChart(all);
  setProgress(13, TOTAL); await yieldToBrowser();
  renderTopCountriesMonthlyChart(all);
  await yieldToBrowser();
  renderCreationCohortsChart(all, stackLabels);
  setProgress(14, TOTAL);
}

// ── Top countries over time ────────────────────────────────────────────────────
function renderTopCountriesTimelineChart(all) {
  if (_exportFastMode) return;
  const id = "chart-top-countries-timeline";
  const th = getTheme();
  // H3: committing cohort only — timelines need a reliable adoption date.
  const rows = all.filter(r => r._commit_adoption === "agentic" && r._month && r._country && inScanWindow(r));
  if (!rows.length) { destroyChart(id); return; }
  const topN = filters.topCountries || 10;
  const totals = {};
  rows.forEach(r => { totals[r._country] = (totals[r._country] || 0) + 1; });
  const top = Object.entries(totals)
    .filter(([, n]) => n >= filters.minCountry)
    .sort((a, b) => b[1] - a[1]).slice(0, topN).map(([c]) => c);
  if (!top.length) { destroyChart(id); return; }
  const months = [...new Set(rows.map(r => r._month))].sort();
  const rawPer = top.map(country => {
    let cum = 0;
    return months.map(m => { cum += rows.filter(r => r._country === country && r._month === m).length; return cum; });
  });
  const finals = rawPer.map(d => d[d.length - 1] || 1);
  const norm = isNormalized(id);
  const datasets = top.map((country, i) => ({
    label: country,
    data: rawPer[i].map(v => norm ? (v / finals[i] * 100) : v),
    _raw: rawPer[i],
    borderColor: PALETTE[i % PALETTE.length],
    backgroundColor: PALETTE[i % PALETTE.length] + "22",
    pointRadius: 0, borderWidth: 2, tension: 0.35, fill: false,
  }));
  mkChart(id, "line", { labels: months, datasets }, commonOpts({
    plugins: {
      legend: { labels: { color: th.text, font: { size: 11 } }, position: "right" },
      tooltip: { mode: "index", intersect: false, callbacks: { label: ctx => {
        const raw = ctx.dataset._raw[ctx.dataIndex] || 0;
        const final = finals[ctx.datasetIndex] || 0;
        const pct = final ? (raw / final * 100) : 0;
        return `${ctx.dataset.label}: ${raw.toLocaleString()} (${pct.toFixed(1)}% of country total)`;
      } } },
    },
    scales: {
      x: { ticks: { color: th.text, maxTicksLimit: 12 }, grid: { color: th.grid } },
      y: { max: norm ? 100 : undefined, ticks: { color: th.text, callback: v => norm ? v + "%" : v }, grid: { color: th.grid }, title: { display: true, text: norm ? "% of country's final cumulative" : "Cumulative agentic repos", color: th.text } },
    },
  }));
  markNormalizable(id);
}

function renderTopCountriesMonthlyChart(all) {
  if (_exportFastMode) return;
  const id = "chart-top-countries-monthly";
  const th = getTheme();
  const rows = all.filter(r => r._commit_adoption === "agentic" && r._month && r._country && inScanWindow(r));
  if (!rows.length) { destroyChart(id); return; }
  const topN = filters.topCountries || 10;
  const totals = {};
  rows.forEach(r => { totals[r._country] = (totals[r._country] || 0) + 1; });
  const top = Object.entries(totals)
    .filter(([, n]) => n >= filters.minCountry)
    .sort((a, b) => b[1] - a[1]).slice(0, topN).map(([c]) => c);
  if (!top.length) { destroyChart(id); return; }
  const months = [...new Set(rows.map(r => r._month))].sort();
  const rawPer = top.map(country => months.map(m => rows.filter(r => r._country === country && r._month === m).length));
  const monthTotals = months.map((_, i) => rawPer.reduce((a, row) => a + row[i], 0));
  const norm = isNormalized(id);
  const datasets = top.map((country, i) => ({
    label: country,
    data: rawPer[i].map((v, j) => norm ? (monthTotals[j] ? v / monthTotals[j] * 100 : 0) : v),
    _raw: rawPer[i],
    backgroundColor: PALETTE[i % PALETTE.length] + "cc",
    borderColor: PALETTE[i % PALETTE.length], borderWidth: 1, borderRadius: 2,
  }));
  mkChart(id, "bar", { labels: months, datasets }, commonOpts({
    plugins: {
      legend: { labels: { color: th.text, font: { size: 11 } }, position: "right" },
      tooltip: { mode: "index", intersect: false, callbacks: { label: ctx => {
        const raw = ctx.dataset._raw[ctx.dataIndex] || 0;
        const total = monthTotals[ctx.dataIndex] || 0;
        const pct = total ? (raw / total * 100) : 0;
        return `${ctx.dataset.label}: ${raw.toLocaleString()} (${pct.toFixed(1)}%)`;
      } } },
    },
    scales: {
      x: { stacked: true, ticks: { color: th.text, maxTicksLimit: 12 }, grid: { color: th.grid } },
      y: { stacked: true, max: norm ? 100 : undefined, ticks: { color: th.text, callback: v => norm ? v + "%" : v }, grid: { color: th.grid }, title: { display: true, text: norm ? "Share of monthly top-N flow" : "New agentic repos", color: th.text } },
    },
  }));
  markNormalizable(id);
}

// ── Time-series extras ─────────────────────────────────────────────────────────
function renderMonthlyNewAdoptersChart(all, stackLabels) {
  if (_exportFastMode) return;
  const id = "chart-monthly-new-adopters";
  const th = getTheme();
  const rows = all.filter(r => r._commit_adoption === "agentic" && r._month && inScanWindow(r));
  if (!rows.length) { destroyChart(id); return; }
  const months = [...new Set(rows.map(r => r._month))].sort();
  const rawPerStack = stackLabels.map(lbl =>
    months.map(m => rows.filter(r => (r._stack || r.stack) === lbl && r._month === m).length));
  const totals = months.map((_, i) => rawPerStack.reduce((a, row) => a + row[i], 0));
  const norm = isNormalized(id);
  const datasets = stackLabels.map((lbl, i) => ({
    label: lbl,
    data: rawPerStack[i].map((v, j) => norm ? (totals[j] ? v / totals[j] * 100 : 0) : v),
    _raw: rawPerStack[i],
    backgroundColor: stackColorForLabel(lbl) + "cc",
    borderColor: stackColorForLabel(lbl), borderWidth: 1, borderRadius: 2,
  }));
  mkChart(id, "bar", { labels: months, datasets }, commonOpts({
    plugins: {
      legend: { labels: { color: th.text, font: { size: 11 } } },
      tooltip: { mode: "index", intersect: false, callbacks: { label: ctx => {
        const raw = ctx.dataset._raw[ctx.dataIndex] || 0;
        const total = totals[ctx.dataIndex] || 0;
        const pct = total ? (raw / total * 100) : 0;
        return `${ctx.dataset.label}: ${raw.toLocaleString()} (${pct.toFixed(1)}%)`;
      } } },
    },
    scales: {
      x: { stacked: true, ticks: { color: th.text, maxTicksLimit: 12 }, grid: { color: th.grid } },
      y: { stacked: true, max: norm ? 100 : undefined, ticks: { color: th.text, callback: v => norm ? v + "%" : v }, grid: { color: th.grid }, title: { display: true, text: norm ? "Share of monthly flow" : "New agentic repos", color: th.text } },
    },
  }));
  markNormalizable(id);
}

function renderCumulativeAdoptersChart(all, stackLabels) {
  if (_exportFastMode) return;
  const id = "chart-cumulative-adopters";
  const th = getTheme();
  const rows = all.filter(r => r._commit_adoption === "agentic" && r._month && inScanWindow(r));
  if (!rows.length) { destroyChart(id); return; }
  const months = [...new Set(rows.map(r => r._month))].sort();
  const rawPerStack = stackLabels.map(lbl => {
    let cum = 0;
    return months.map(m => { cum += rows.filter(r => (r._stack || r.stack) === lbl && r._month === m).length; return cum; });
  });
  const finals = rawPerStack.map(d => d[d.length - 1] || 0);
  const norm = isNormalized(id);
  const datasets = stackLabels.map((lbl, i) => {
    const color = stackColorForLabel(lbl);
    const final = finals[i] || 1;
    return {
      label: lbl,
      data: rawPerStack[i].map(v => norm ? (v / final * 100) : v),
      _raw: rawPerStack[i],
      borderColor: color,
      backgroundColor: color + "33",
      pointRadius: 0, borderWidth: 2.2, tension: 0.35, fill: !norm,
    };
  });
  mkChart(id, "line", { labels: months, datasets }, commonOpts({
    plugins: {
      legend: { labels: { color: th.text, font: { size: 11 } } },
      tooltip: { mode: "index", intersect: false, callbacks: { label: ctx => {
        const raw = ctx.dataset._raw[ctx.dataIndex] || 0;
        const final = finals[ctx.datasetIndex] || 0;
        const pct = final ? (raw / final * 100) : 0;
        return `${ctx.dataset.label}: ${raw.toLocaleString()} (${pct.toFixed(1)}% of stack total)`;
      } } },
    },
    scales: {
      x: { ticks: { color: th.text, maxTicksLimit: 12 }, grid: { color: th.grid } },
      y: { max: norm ? 100 : undefined, ticks: { color: th.text, callback: v => norm ? v + "%" : v }, grid: { color: th.grid }, title: { display: true, text: norm ? "% of stack's final cumulative" : "Cumulative agentic repos", color: th.text } },
    },
  }));
  markNormalizable(id);
}

function parseIsoDays(a, b) {
  if (!a || !b) return null;
  const da = Date.parse(a), db = Date.parse(b);
  if (isNaN(da) || isNaN(db)) return null;
  return Math.max(0, Math.round((db - da) / 86400000));
}

const RETROFIT_BUCKETS = ["Greenfield (≤7d)","Fast (7–30d)","Normal (1–3mo)","Slow (3–12mo)","Retrofit (1y+)"];
function retrofitBucket(days) {
  if (days == null || isNaN(days) || days < 0) return null;
  if (days <=   7) return "Greenfield (≤7d)";
  if (days <=  30) return "Fast (7–30d)";
  if (days <=  90) return "Normal (1–3mo)";
  if (days <= 365) return "Slow (3–12mo)";
  return "Retrofit (1y+)";
}

const AGE_DELAY_BINS = [
  { label: "<1mo",    max: 30 },
  { label: "1–3mo",   max: 90 },
  { label: "3–6mo",   max: 180 },
  { label: "6–12mo",  max: 365 },
  { label: "1–2yr",   max: 730 },
  { label: "2–3yr",   max: 1095 },
  { label: "3yr+",    max: Infinity },
];
function ageDelayBinIndex(days) {
  for (let i = 0; i < AGE_DELAY_BINS.length; i++) {
    if (days <= AGE_DELAY_BINS[i].max) return i;
  }
  return AGE_DELAY_BINS.length - 1;
}

function renderAgeDelayHistogram(all, stackLabels) {
  if (_exportFastMode) return;
  const canvas = document.getElementById("chart-age-delay-hist");
  if (!canvas) return;
  const th = getTheme();
  const rows = all
    .filter(r => r._lbl === "agentic" && r._first_signal_at && r._repo_created_at && inScanWindow(r))
    .map(r => ({ stack: r._stack || r.stack, days: parseIsoDays(r._repo_created_at, r._first_signal_at) }))
    .filter(r => r.days != null && r.days >= 0);
  if (!rows.length) { destroyChart("chart-age-delay-hist"); return; }
  const datasets = stackLabels.map(lbl => {
    const srows = rows.filter(r => r.stack === lbl);
    const n = srows.length || 1;
    const counts = AGE_DELAY_BINS.map(() => 0);
    srows.forEach(r => { counts[ageDelayBinIndex(r.days)]++; });
    return {
      label: `${lbl} (n=${srows.length.toLocaleString()})`,
      data: counts.map(c => c / n * 100),
      _raw: counts,
      _n: srows.length,
      backgroundColor: stackColorForLabel(lbl) + "cc",
      borderColor: stackColorForLabel(lbl),
      borderWidth: 1,
      borderRadius: 3,
    };
  });
  mkChart("chart-age-delay-hist", "bar", {
    labels: AGE_DELAY_BINS.map(b => b.label),
    datasets,
  }, commonOpts({
    plugins: {
      legend: { position: "top", labels: { color: th.text, font: { size: 11 }, boxWidth: 10 } },
      tooltip: {
        callbacks: {
          label: ctx => {
            const n = ctx.dataset._raw[ctx.dataIndex];
            const t = ctx.dataset._n;
            const pctV = t ? (n / t * 100).toFixed(1) : "0";
            return `${ctx.dataset.label.split(" (")[0]}: ${n.toLocaleString()} repos (${pctV}%)`;
          },
        },
      },
    },
    scales: {
      x: { ticks: { color: th.text }, grid: { color: th.grid }, title: { display: true, text: "Gap between repo creation and first AI signal", color: th.text } },
      y: { ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid }, title: { display: true, text: "Share of stack's agentic repos", color: th.text } },
    },
  }));
}

function renderRetrofitVsGreenfieldChart(all, stackLabels) {
  const th = getTheme();
  const rows = all
    .filter(r => r._lbl === "agentic" && r._first_signal_at && r._repo_created_at && inScanWindow(r))
    .map(r => Object.assign({}, r, { _gap_days: parseIsoDays(r._repo_created_at, r._first_signal_at) }))
    .filter(r => r._gap_days != null && r._gap_days >= 0);
  if (!rows.length) { destroyChart("chart-retrofit-greenfield"); return; }
  const BUCKET_COLORS = ["#2a9d8f","#8ecae6","#e9c46a","#f4a261","#6c757d"];
  const datasets = RETROFIT_BUCKETS.map((b, i) => ({
    label: b,
    data: stackLabels.map(lbl => {
      const srows = rows.filter(r => (r._stack || r.stack) === lbl);
      return srows.length ? srows.filter(r => retrofitBucket(r._gap_days) === b).length / srows.length * 100 : 0;
    }),
    backgroundColor: BUCKET_COLORS[i] + "cc",
    borderRadius: 2,
  }));
  mkChart("chart-retrofit-greenfield", "bar", { labels: stackLabels, datasets }, commonOpts({
    scales: {
      x: { stacked: true, ticks: { color: th.text }, grid: { color: th.grid } },
      y: { stacked: true, max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid },
           title: { display: true, text: "Share of agentic repos", color: th.text } },
    },
  }));
}

function renderAdoptionMomentumChart(all, stackLabels) {
  // What % of agentic repos had their first signal inside each lookback window?
  const th = getTheme();
  const rows = all.filter(r => r._lbl === "agentic" && r._first_signal_days_ago != null);
  if (!rows.length) { destroyChart("chart-adoption-momentum"); return; }
  const WINDOWS = [
    { label: "≤30d",  days: 30 },
    { label: "≤90d",  days: 90 },
    { label: "≤180d", days: 180 },
    { label: "≤365d", days: 365 },
  ];
  const datasets = stackLabels.map(lbl => {
    const srows = rows.filter(r => (r._stack || r.stack) === lbl);
    const n = srows.length || 1;
    return {
      label: lbl,
      data: WINDOWS.map(w => srows.filter(r => r._first_signal_days_ago <= w.days).length / n * 100),
      backgroundColor: stackColorForLabel(lbl) + "cc",
      borderColor: stackColorForLabel(lbl), borderWidth: 1, borderRadius: 3,
    };
  });
  mkChart("chart-adoption-momentum", "bar", { labels: WINDOWS.map(w => w.label), datasets }, commonOpts({
    scales: {
      x: { ticks: { color: th.text }, grid: { color: th.grid },
           title: { display: true, text: "Lookback window (first AI signal within)", color: th.text } },
      y: { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid },
           title: { display: true, text: "% of agentic repos", color: th.text } },
    },
  }));
}

function renderAuthoredDepthChart(all, stackLabels) {
  if (_exportFastMode) return;
  // Distribution of AI-authored commit depth per stack. Uses commit_ratio tiers.
  // Shows how many repos are "flirting" vs "saturated".
  const th = getTheme();
  const rows = all.filter(r => r._lbl === "agentic" && r._density != null);
  if (!rows.length) { destroyChart("chart-authored-depth"); return; }
  const SEG_COLORS = { "Config-only (0%)":"#E0E0E0","Low (<10%)":"#FFE082","Medium (10–40%)":"#FFB74D","High (40–80%)":"#64B5F6","Full (≥80%)":"#1565C0" };
  const datasets = DENSITY_BUCKET_ORDER.map(b => ({
    label: b,
    data: stackLabels.map(lbl => {
      const srows = rows.filter(r => (r._stack || r.stack) === lbl);
      return srows.length ? srows.filter(r => densityBucket(r._density) === b).length / srows.length * 100 : 0;
    }),
    backgroundColor: SEG_COLORS[b] + "cc",
    borderRadius: 2,
  }));
  mkChart("chart-authored-depth", "bar", { labels: stackLabels, datasets }, commonOpts({
    scales: {
      x: { stacked: true, ticks: { color: th.text }, grid: { color: th.grid } },
      y: { stacked: true, max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid },
           title: { display: true, text: "Agentic repos by AI-commit depth", color: th.text } },
    },
  }));
}

function renderAgentEmergenceChart(all) {
  if (_exportFastMode) return;
  const id = "chart-agent-emergence";
  const th = getTheme();
  const rows = all.filter(r => r._commit_adoption === "agentic" && r._month && r._primary_agent && inScanWindow(r));
  if (!rows.length) { destroyChart(id); return; }
  const months = [...new Set(rows.map(r => r._month))].sort();
  const counts = {};
  rows.forEach(r => { counts[r._primary_agent] = (counts[r._primary_agent] || 0) + 1; });
  const topAgents = Object.entries(counts)
    .filter(([a]) => a && !(a === "Generic" && filters.hideGeneric))
    .sort((a, b) => b[1] - a[1]).slice(0, 6).map(([a]) => a);
  const rawPerAgent = topAgents.map(agent => {
    let cum = 0;
    return months.map(m => { cum += rows.filter(r => r._primary_agent === agent && r._month === m).length; return cum; });
  });
  const finals = rawPerAgent.map(d => d[d.length - 1] || 1);
  const norm = isNormalized(id);
  const datasets = topAgents.map((agent, i) => ({
    label: agent,
    data: rawPerAgent[i].map(v => norm ? (v / finals[i] * 100) : v),
    _raw: rawPerAgent[i],
    borderColor: PALETTE[i % PALETTE.length],
    backgroundColor: PALETTE[i % PALETTE.length] + "22",
    pointRadius: 0, borderWidth: 2.2, tension: 0.35, fill: false,
  }));
  mkChart(id, "line", { labels: months, datasets }, commonOpts({
    plugins: {
      legend: { labels: { color: th.text, font: { size: 11 } }, position: "right" },
      tooltip: { mode: "index", intersect: false, callbacks: { label: ctx => {
        const raw = ctx.dataset._raw[ctx.dataIndex] || 0;
        const final = finals[ctx.datasetIndex] || 0;
        const pct = final ? (raw / final * 100) : 0;
        return `${ctx.dataset.label}: ${raw.toLocaleString()} (${pct.toFixed(1)}% of agent total)`;
      } } },
    },
    scales: {
      x: { ticks: { color: th.text, maxTicksLimit: 12 }, grid: { color: th.grid } },
      y: { max: norm ? 100 : undefined, ticks: { color: th.text, callback: v => norm ? v + "%" : v }, grid: { color: th.grid }, title: { display: true, text: norm ? "% of agent's final footprint" : "Cumulative repos", color: th.text } },
    },
  }));
  markNormalizable(id);
}

function renderRecencyDepthChart(all, stackLabels) {
  if (_exportFastMode) return;
  const th = getTheme();
  const DEPTHS = ADOPTION_DEPTH_ORDER.filter(l => l !== "none");
  buildCompareSlots("compare-recency-depth-stacks", stackLabels, (id, lbl) => {
    const rows = all.filter(r => (r._stack || r.stack) === lbl && r._first_signal_days_ago != null);
    if (!rows.length) return;
    const rawPerDepth = DEPTHS.map(lvl =>
      RECENCY_ORDER.map(b => rows.filter(r => recencyBucket(r._first_signal_days_ago) === b && r._level === lvl).length)
    );
    const totals = RECENCY_ORDER.map((_, i) => rawPerDepth.reduce((acc, row) => acc + row[i], 0));
    const norm = isNormalized(id);
    const datasets = DEPTHS.map((lvl, i) => ({
      label: lvl,
      data: rawPerDepth[i].map((v, j) => norm ? (totals[j] ? v / totals[j] * 100 : 0) : v),
      _raw: rawPerDepth[i],
      backgroundColor: ADOPTION_DEPTH_COLORS[lvl] + "cc",
      borderRadius: 2,
    }));
    mkChart(id, "bar", { labels: RECENCY_ORDER, datasets }, commonOpts({
      plugins: {
        legend: { position: "bottom", labels: { color: th.text, font: { size: 11 }, boxWidth: 10 } },
        tooltip: { mode: "index", intersect: false, callbacks: {
          label: ctx => {
            const raw = ctx.dataset._raw ? ctx.dataset._raw[ctx.dataIndex] : ctx.parsed.y;
            const total = totals[ctx.dataIndex] || 0;
            const pct = total ? (raw / total * 100) : 0;
            return `${ctx.dataset.label}: ${raw.toLocaleString()} (${pct.toFixed(1)}%)`;
          },
        } },
      },
      scales: {
        x: { stacked: true, ticks: { color: th.text }, grid: { color: th.grid }, title: { display: true, text: "Days since first signal", color: th.text } },
        y: { stacked: true, max: norm ? 100 : undefined, ticks: { color: th.text, callback: v => norm ? v + "%" : v }, grid: { color: th.grid }, title: { display: true, text: norm ? "% of bucket" : "Repos", color: th.text } },
      },
    }));
    markNormalizable(id);
  });
}

// ══════════════════════════════════════════════════════════════════════════════
// TAB 5: SIZE
// ══════════════════════════════════════════════════════════════════════════════
function renderSize() {
  const all = getFilteredRows();
  const stackLabels = [...new Set(all.map(r => r._stack || r.stack))];
  const th = getTheme();

  // Stars by tertile
  const withStars = all.filter(r => r.stars != null && r.stars !== "");
  if (withStars.length) {
    const TERTILE_LABELS = ["Small","Medium","Large"];
    const tertileDatasets = stackLabels.map(lbl => {
      const rows = withStars.filter(r => (r._stack || r.stack) === lbl).map(r => ({ ...r, _stars: parseFloat(r.stars) })).filter(r => !isNaN(r._stars)).sort((a, b) => a._stars - b._stars);
      if (rows.length < 3) return null;
      const t = Math.floor(rows.length / 3);
      const groups = [rows.slice(0, t), rows.slice(t, 2 * t), rows.slice(2 * t)];
      return {
        label: lbl,
        data: groups.map(g => g.filter(r => r._adopted).length / (g.length || 1) * 100),
        backgroundColor: stackColorForLabel(lbl) + "cc",
        borderColor: stackColorForLabel(lbl), borderWidth: 1, borderRadius: 3,
      };
    }).filter(Boolean);
    if (tertileDatasets.length) {
      mkChart("chart-size-tertile", "bar", { labels: TERTILE_LABELS, datasets: tertileDatasets },
        commonOpts({ scales: { x: { ticks: { color: th.text }, grid: { color: th.grid } }, y: { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid } } } }));
    }

    // Median stars by adoption category
    const CAT_LABELS = ["No AI","Agentic"];
    const CAT_KEYS   = ["none","agentic"];
    const starsDatasets = stackLabels.map(lbl => {
      const rows = withStars.filter(r => (r._stack || r.stack) === lbl);
      return {
        label: lbl,
        data: CAT_KEYS.map(cat => {
          const g = rows.filter(r => r._lbl === cat).map(r => parseFloat(r.stars)).filter(v => !isNaN(v)).sort((a, b) => a - b);
          return g.length ? g[Math.floor(g.length / 2)] : 0;
        }),
        backgroundColor: stackColorForLabel(lbl) + "cc", borderColor: stackColorForLabel(lbl), borderWidth: 1, borderRadius: 3,
      };
    });
    mkChart("chart-size-stars", "bar", { labels: CAT_LABELS, datasets: starsDatasets },
      commonOpts({ scales: { x: { ticks: { color: th.text }, grid: { color: th.grid } }, y: { ticks: { color: th.text }, grid: { color: th.grid } } } }));
  }

  // Median commits by adoption category (if column exists)
  const withCommits = all.filter(r => r._commits != null);
  if (withCommits.length) {
    const CAT_LABELS = ["No AI","Agentic"];
    const CAT_KEYS   = ["none","agentic"];
    const commitsDatasets = stackLabels.map(lbl => {
      const rows = withCommits.filter(r => (r._stack || r.stack) === lbl);
      return {
        label: lbl,
        data: CAT_KEYS.map(cat => {
          const g = rows.filter(r => r._lbl === cat).map(r => r._commits).filter(v => !isNaN(v)).sort((a, b) => a - b);
          return g.length ? g[Math.floor(g.length / 2)] : 0;
        }),
        backgroundColor: stackColorForLabel(lbl) + "cc", borderColor: stackColorForLabel(lbl), borderWidth: 1, borderRadius: 3,
      };
    });
    mkChart("chart-size-commits", "bar", { labels: CAT_LABELS, datasets: commitsDatasets },
      commonOpts({ scales: { x: { ticks: { color: th.text }, grid: { color: th.grid } }, y: { ticks: { color: th.text }, grid: { color: th.grid } } } }));
  } else {
    destroyChart("chart-size-commits");
  }

  // Commits tertile adoption rate (Small / Medium / Large by commit count)
  renderTertileAdoptionChart(
    "chart-size-commits-tertile",
    all.filter(r => r._commits != null).map(r => Object.assign({}, r, { _sizeVal: r._commits })),
    stackLabels,
    "commits",
  );

}

// ── Helpers: tertile adoption chart + empty-state ──────────────────────────────
function renderTertileAdoptionChart(canvasId, rowsWithSize, stackLabels, label) {
  if (_exportFastMode && !EXPORT_HIGHLIGHT_IDS.has(canvasId)) return;
  const th = getTheme();
  if (!rowsWithSize.length) {
    showEmptyCanvas(canvasId, `No ${label} data in uploaded CSVs.`);
    return;
  }
  const TERTILE_LABELS = ["Small","Medium","Large"];
  const datasets = stackLabels.map(lbl => {
    const rows = rowsWithSize.filter(r => (r._stack || r.stack) === lbl).sort((a, b) => a._sizeVal - b._sizeVal);
    if (rows.length < 3) return null;
    const t = Math.floor(rows.length / 3);
    const groups = [rows.slice(0, t), rows.slice(t, 2 * t), rows.slice(2 * t)];
    return {
      label: lbl,
      data: groups.map(g => g.filter(r => r._adopted).length / (g.length || 1) * 100),
      backgroundColor: stackColorForLabel(lbl) + "cc",
      borderColor: stackColorForLabel(lbl), borderWidth: 1, borderRadius: 3,
    };
  }).filter(Boolean);
  if (!datasets.length) { showEmptyCanvas(canvasId, `Not enough ${label} data per stack (need ≥3 repos).`); return; }
  mkChart(canvasId, "bar", { labels: TERTILE_LABELS, datasets },
    commonOpts({ scales: {
      x: { ticks: { color: th.text }, grid: { color: th.grid }, title: { display: true, text: label, color: th.text } },
      y: { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid } },
    } }));
}

function showEmptyCanvas(canvasId, msg) {
  destroyChart(canvasId);
  const el = document.getElementById(canvasId);
  if (!el || !el.parentNode) return;
  // If we've already replaced it with a note, update text.
  const existing = el.parentNode.querySelector(`.compare-empty-note[data-for="${canvasId}"]`);
  if (existing) { existing.textContent = msg; return; }
  const note = document.createElement("div");
  note.className = "compare-empty-note";
  note.dataset.for = canvasId;
  note.textContent = msg;
  // Keep the canvas in DOM but hidden so download wiring can skip it.
  el.style.display = "none";
  el.parentNode.insertBefore(note, el);
}

// ══════════════════════════════════════════════════════════════════════════════
// TAB 6: DEPTH & ECOSYSTEMS
// ══════════════════════════════════════════════════════════════════════════════
async function renderDepth() {
  const all = getFilteredRows();
  const stackLabels = [...new Set(all.map(r => r._stack || r.stack))];
  const th = getTheme();
  const setProgress = () => {};  // No-op: loader shows animated dots only.
  const TOTAL = 8;

  renderSemanticsCoverageChart(all, stackLabels);
  setProgress(1, TOTAL); await yieldToBrowser();
  renderHistoryCoverageChart(all, stackLabels);
  setProgress(2, TOTAL); await yieldToBrowser();

  // Framework adoption rate per stack (real data from package.json scans; JS/TS only).
  // Floor: n >= 100 repos per framework to kill small-sample noise.
  // Rank: top 18 by repo count (dominant frameworks, not by headline rate).
  // Baseline: dashed vertical line = stack's overall adoption rate.
  const haveFrameworks = all.some(r => r._frameworks && r._frameworks.length);
  const FW_FLOOR = 100;
  const FW_TOP = 18;
  if (haveFrameworks) {
    buildCompareSlots("compare-ecosystem-stacks", stackLabels, (id, lbl) => {
      const stackRows = all.filter(r => (r._stack || r.stack) === lbl);
      const baseline = stackRows.length
        ? stackRows.filter(r => r._adopted).length / stackRows.length * 100
        : null;
      const rows = stackRows.filter(r => r._frameworks && r._frameworks.length);
      if (!rows.length) return;
      const fwMap = {};
      rows.forEach(r => r._frameworks.forEach(f => {
        if (!fwMap[f]) fwMap[f] = { n: 0, adopted: 0 };
        fwMap[f].n++;
        if (r._adopted) fwMap[f].adopted++;
      }));
      const stats = Object.entries(fwMap)
        .filter(([, v]) => v.n >= FW_FLOOR)
        .map(([f, v]) => ({ f, n: v.n, rate: v.adopted / v.n * 100 }))
        .sort((a, b) => b.n - a.n)
        .slice(0, FW_TOP)
        .reverse(); // reverse so largest sits at top of horizontal bar
      if (!stats.length) return;
      const color = stackColorForLabel(lbl);
      mkChart(id, "bar", {
        labels: stats.map(s => `${s.f} (n=${s.n.toLocaleString()})`),
        datasets: [{ label: "Adoption Rate", data: stats.map(s => s.rate),
          backgroundColor: stats.map(s => color + "cc"),
          borderColor: color, borderWidth: 1, borderRadius: 4 }],
      }, commonOpts({ indexAxis: "y", plugins: {
          legend: { display: false },
          verticalRef: baseline != null ? {
            value: baseline,
            label: `stack avg ${baseline.toFixed(1)}%`,
            color: "#E53935",
          } : undefined,
          tooltip: { callbacks: { label: ctx => {
            const s = stats[ctx.dataIndex];
            const adopted = Math.round(s.rate * s.n / 100);
            const vsAvg = baseline != null ? ` (${s.rate >= baseline ? "+" : ""}${(s.rate - baseline).toFixed(1)}pp vs stack avg)` : "";
            return `${s.rate.toFixed(1)}%  (${adopted.toLocaleString()}/${s.n.toLocaleString()})${vsAvg}`;
          } } },
        },
        scales: { x: { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid }, title: { display: true, text: "Adoption rate", color: th.text } },
                  y: { ticks: { color: th.text, font: { size: 10 } }, grid: { display: false } } },
      }), [verticalRefLinePlugin]);
    }, { tall: true });
  } else {
    const host = document.getElementById("compare-ecosystem-stacks");
    if (host) host.innerHTML = '<p class="muted">No framework data in the uploaded CSVs. Framework columns are populated for JS/TS only (from package.json scans). Upload a JS/TS integrated CSV with the <code>frameworks</code> column to see this chart.</p>';
  }
  setProgress(3, TOTAL); await yieldToBrowser();

  // Framework adoption dot plot — same top-18 slice, dot area ∝ repo count.
  if (haveFrameworks) {
    buildCompareSlots("compare-framework-dotplot-stacks", stackLabels, (id, lbl) => {
      const stackRows = all.filter(r => (r._stack || r.stack) === lbl);
      const baseline = stackRows.length
        ? stackRows.filter(r => r._adopted).length / stackRows.length * 100
        : null;
      const rows = stackRows.filter(r => r._frameworks && r._frameworks.length);
      if (!rows.length) return;
      const fwMap = {};
      rows.forEach(r => r._frameworks.forEach(f => {
        if (!fwMap[f]) fwMap[f] = { n: 0, adopted: 0 };
        fwMap[f].n++;
        if (r._adopted) fwMap[f].adopted++;
      }));
      const stats = Object.entries(fwMap)
        .filter(([, v]) => v.n >= FW_FLOOR)
        .map(([f, v]) => ({ f, n: v.n, rate: v.adopted / v.n * 100 }))
        .sort((a, b) => b.n - a.n)
        .slice(0, FW_TOP);
      if (!stats.length) return;
      // Sort stats alphabetically so the y-axis reads top-to-bottom.
      stats.sort((a, b) => b.n - a.n);
      const maxN = Math.max(...stats.map(s => s.n));
      const minR = 5, maxR = 26;
      const scaleR = n => minR + (maxR - minR) * Math.sqrt(n / maxN);
      const labels = stats.map(s => s.f);
      const color = stackColorForLabel(lbl);
      const bubbles = stats.map((s, i) => ({
        x: s.rate,
        y: i,
        r: scaleR(s.n),
        _n: s.n,
        _rate: s.rate,
        _f: s.f,
      }));
      mkChart(id, "bubble", {
        datasets: [{
          label: lbl,
          data: bubbles,
          backgroundColor: color + "88",
          borderColor: color,
          borderWidth: 1.5,
        }],
      }, commonOpts({
        plugins: {
          legend: { display: false },
          verticalRef: baseline != null ? {
            value: baseline,
            label: `stack avg ${baseline.toFixed(1)}%`,
            color: "#E53935",
          } : undefined,
          tooltip: { callbacks: {
            title: items => items.length ? items[0].raw._f : "",
            label: ctx => {
              const d = ctx.raw;
              const vsAvg = baseline != null ? ` (${d._rate >= baseline ? "+" : ""}${(d._rate - baseline).toFixed(1)}pp vs avg)` : "";
              return [`${d._rate.toFixed(1)}%${vsAvg}`, `n=${d._n.toLocaleString()} repos`];
            },
          } },
        },
        scales: {
          x: { min: 0, max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid }, title: { display: true, text: "Adoption rate", color: th.text } },
          y: {
            min: -0.5, max: stats.length - 0.5, reverse: true,
            ticks: {
              color: th.text, stepSize: 1,
              font: { size: 10 },
              callback: v => labels[v] || "",
            },
            grid: { color: th.grid },
          },
        },
      }), [verticalRefLinePlugin]);
    }, { tall: true });
  } else {
    const host = document.getElementById("compare-framework-dotplot-stacks");
    if (host) host.innerHTML = '<p class="muted">No framework data in the uploaded CSVs. (JS/TS only, requires <code>frameworks</code> column.)</p>';
  }
  setProgress(4, TOTAL); await yieldToBrowser();

  // Agent market share over time (already percent-based)
  // H3: committing cohort only — timelines need a reliable adoption date.
  const dated = all.filter(r => r._commit_adoption === "agentic" && r._month && inScanWindow(r));
  if (dated.length) {
    const globalCounts = {};
    dated.forEach(r => r._agents.forEach(a => { globalCounts[a] = (globalCounts[a] || 0) + 1; }));
    const topN = 7;
    const topAgents = Object.entries(globalCounts).sort((a, b) => b[1] - a[1]).slice(0, topN).map(([a]) => a);
    const months = [...new Set(dated.map(r => r._month))].sort();
    const perMonthG = months.map(m => dated.filter(r => r._month === m));
    const msDatasets = topAgents.map((agent, i) => ({
      label: agent,
      data: perMonthG.map(g => g.length < 5 ? null : g.filter(r => r._agents.includes(agent)).length / g.length * 100),
      _counts: perMonthG.map(g => g.filter(r => r._agents.includes(agent)).length),
      _denoms: perMonthG.map(g => g.length),
      borderColor: PALETTE[i % PALETTE.length],
      backgroundColor: PALETTE[i % PALETTE.length] + "14",
      pointRadius: 0, borderWidth: 2.2, tension: 0.4, spanGaps: true, fill: false,
    }));
    mkChart("chart-agent-market-share", "line", { labels: months, datasets: msDatasets }, commonOpts({
      plugins: {
        legend: { labels: { color: th.text, font: { size: 11 } }, position: "right" },
        tooltip: { mode: "index", intersect: false, callbacks: { label: ctx => {
          const c = ctx.dataset._counts[ctx.dataIndex];
          const d = ctx.dataset._denoms[ctx.dataIndex];
          if (ctx.parsed.y == null) return `${ctx.dataset.label}: — (n<5)`;
          return `${ctx.dataset.label}: ${ctx.parsed.y.toFixed(1)}% (${c}/${d})`;
        } } },
      },
      scales: {
        x: { ticks: { color: th.text, maxTicksLimit: 12 }, grid: { color: th.grid } },
        y: { ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid }, title: { display: true, text: "Share of agentic repos that month", color: th.text } },
      },
    }));
  }
  setProgress(5, TOTAL); await yieldToBrowser();

  // Tool co-occurrence heatmap
  const agentic = all.filter(r => r._lbl === "agentic");
  if (agentic.length) {
    const globalCounts = {};
    agentic.forEach(r => r._agents.forEach(a => { globalCounts[a] = (globalCounts[a] || 0) + 1; }));
    const topAgents = Object.entries(globalCounts).sort((a, b) => b[1] - a[1]).slice(0, 10).map(([a]) => a);
    // Matrix: pct of repos with row-agent that also have col-agent
    const matrix = {};
    topAgents.forEach(a => { matrix[a] = {}; topAgents.forEach(b => { matrix[a][b] = 0; }); });
    agentic.forEach(r => {
      const present = new Set(r._agents);
      topAgents.filter(a => present.has(a)).forEach(a => {
        topAgents.forEach(b => { if (present.has(b)) matrix[a][b]++; });
      });
    });
    buildHeatmapTable("compare-cooccurrence-table", topAgents, topAgents, (rowA, colB) => {
      const denom = matrix[rowA][rowA];
      if (!denom) return { val: null, label: "—" };
      const val = matrix[rowA][colB] / denom * 100;
      return { val, label: val.toFixed(0) + "%" };
    }, "Agent ↓ / Agent →", "");
  }
  setProgress(6, TOTAL); await yieldToBrowser();

  // License adoption chart — cross-stack
  renderLicenseAdoption(all, stackLabels);
  setProgress(7, TOTAL); await yieldToBrowser();

  // JS/TS-only composition section (seed-phase lockfile / language / stratum).
  renderJstsComposition(all);
  await yieldToBrowser();
  renderIntensityDistributionChart(all, stackLabels);
  setProgress(8, TOTAL);
}

// ══════════════════════════════════════════════════════════════════════════════
// LICENSE ADOPTION — adoption rate per license bucket per stack
// ══════════════════════════════════════════════════════════════════════════════
const MIN_LICENSE_SAMPLE = 30;
function renderLicenseAdoption(all, stackLabels) {
  if (_exportFastMode) return;
  const th = getTheme();
  if (!document.getElementById("chart-license-adoption")) return;
  const labels = LICENSE_BUCKET_ORDER.map(k => LICENSE_BUCKET_LABELS[k]);
  const datasets = stackLabels.map(lbl => {
    const rows = all.filter(r => (r._stack || r.stack) === lbl);
    const ns = LICENSE_BUCKET_ORDER.map(b => rows.filter(r => r._license_bucket === b).length);
    const data = LICENSE_BUCKET_ORDER.map((b, i) => {
      if (ns[i] < MIN_LICENSE_SAMPLE) return null;
      const g = rows.filter(r => r._license_bucket === b);
      return g.filter(r => r._adopted).length / g.length * 100;
    });
    return {
      label: lbl,
      data,
      _n: ns,
      backgroundColor: stackColorForLabel(lbl) + "cc",
      borderColor: stackColorForLabel(lbl), borderWidth: 1, borderRadius: 3,
    };
  });
  mkChart("chart-license-adoption", "bar", { labels, datasets }, commonOpts({
    plugins: {
      legend: { labels: { color: th.text, font: { size: 11 } } },
      tooltip: { callbacks: { label: ctx => {
        const n = ctx.dataset._n[ctx.dataIndex] || 0;
        const v = ctx.parsed.y;
        if (v == null) {
          if (n === 0) return `${ctx.dataset.label}: no repos in this bucket`;
          return `${ctx.dataset.label}: hidden — n=${n} below floor of ${MIN_LICENSE_SAMPLE}`;
        }
        return `${ctx.dataset.label}: ${v.toFixed(1)}%  (n=${n.toLocaleString()})`;
      } } },
    },
    scales: {
      x: { ticks: { color: th.text, font: { size: 10 } }, grid: { color: th.grid } },
      y: { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid }, title: { display: true, text: "Adoption rate (% agentic)", color: th.text } },
    },
  }));
}

// ══════════════════════════════════════════════════════════════════════════════
// JS/TS STACK COMPOSITION (seed-phase ecosystem / language / size stratum)
// ══════════════════════════════════════════════════════════════════════════════
function renderJstsComposition(all) {
  if (_exportFastMode) return;
  const host = document.getElementById("compare-jsts-composition");
  if (!host) return;
  const stacksWithJstsCols = new Set(
    all.filter(r => r._ecosystem_type || r._size_stratum)
       .map(r => r._stack || r.stack)
       .filter(Boolean)
  );
  const rows = all.filter(r => stacksWithJstsCols.has(r._stack || r.stack));
  const hasData = rows.length > 0;
  host.hidden = !hasData;
  if (!hasData) return;

  renderJstsBar(rows, "chart-jsts-ecosystem", r => r._ecosystem_type,
    ["npm","pnpm","npm_no_lock","vanilla","yarn","deno","bun","unknown"]);
  renderJstsBar(rows, "chart-jsts-size-stratum", r => r._size_stratum,
    ["small","medium","large"]);
}

function renderJstsBar(rows, canvasId, keyFn, order) {
  if (_exportFastMode) return;
  const th = getTheme();
  const map = {};
  rows.forEach(r => {
    const k = keyFn(r);
    if (!k) return;
    if (!map[k]) map[k] = { n: 0, adopted: 0 };
    map[k].n++;
    if (r._adopted) map[k].adopted++;
  });
  let stats = Object.entries(map).map(([k, v]) => ({ k, n: v.n, adopted: v.adopted, rate: v.n ? v.adopted / v.n * 100 : 0 }));
  if (order && order.length) {
    const pos = Object.fromEntries(order.map((o, i) => [o.toLowerCase(), i]));
    stats = stats.filter(s => pos[s.k.toLowerCase()] != null)
                 .concat(stats.filter(s => pos[s.k.toLowerCase()] == null))
                 .sort((a, b) => {
                   const pa = pos[a.k.toLowerCase()]; const pb = pos[b.k.toLowerCase()];
                   if (pa != null && pb != null) return pa - pb;
                   if (pa != null) return -1; if (pb != null) return 1;
                   return b.n - a.n;
                 });
  } else {
    stats.sort((a, b) => b.n - a.n);
  }
  if (!stats.length) { destroyChart(canvasId); return; }
  const color = stackColorForLabel("JS/TS") || PALETTE[1];
  mkChart(canvasId, "bar", {
    labels: stats.map(s => `${s.k} (n=${s.n.toLocaleString()})`),
    datasets: [{ label: "Adoption Rate", data: stats.map(s => s.rate),
      backgroundColor: stats.map(s => s.n < 30 ? color + "66" : color + "cc"),
      borderColor: color, borderWidth: 1, borderRadius: 4 }],
  }, commonOpts({
    indexAxis: "y",
    plugins: { legend: { display: false }, tooltip: { callbacks: { label: ctx => {
      const s = stats[ctx.dataIndex];
      const flag = s.n < 30 ? "  ⚠ small sample" : "";
      return `${s.rate.toFixed(1)}%  (${s.adopted.toLocaleString()}/${s.n.toLocaleString()})${flag}`;
    } } } },
    scales: {
      x: { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid },
           title: { display: true, text: "Adoption rate", color: th.text } },
      y: { ticks: { color: th.text, font: { size: 11 } }, grid: { display: false } },
    },
  }));
}

function renderSemanticsCoverageChart(all, stackLabels) {
  if (_exportFastMode) return;
  const th = getTheme();
  const rows = all.filter(r => r._semantics && r._semantics.length);
  if (!rows.length) { destroyChart("chart-semantics-coverage"); return; }
  const semKeys = ["configuration","activity","authorship","historical_lineage","generated_code"];
  const semLabels = ["Configuration","Activity","Authorship","Historical","Generated"];
  const datasets = stackLabels.map(lbl => {
    const srows = rows.filter(r => (r._stack || r.stack) === lbl);
    return {
      label: lbl,
      data: semKeys.map(k => srows.length ? srows.filter(r => r._semantics.includes(k)).length / srows.length * 100 : 0),
      backgroundColor: stackColorForLabel(lbl) + "cc",
      borderRadius: 3,
    };
  });
  mkChart("chart-semantics-coverage", "bar", { labels: semLabels, datasets }, commonOpts({
    scales: {
      x: { ticks: { color: th.text }, grid: { color: th.grid } },
      y: { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid } },
    },
  }));
}

function renderHistoryCoverageChart(all, stackLabels) {
  if (_exportFastMode) return;
  const th = getTheme();
  const rows = all.filter(r => r._history_coverage != null);
  if (!rows.length) { destroyChart("chart-history-coverage"); return; }
  const buckets = ["0–20%","20–40%","40–60%","60–80%","80–100%"];
  function bin(v) {
    if (v == null) return null;
    if (v < 0.2) return "0–20%";
    if (v < 0.4) return "20–40%";
    if (v < 0.6) return "40–60%";
    if (v < 0.8) return "60–80%";
    return "80–100%";
  }
  const datasets = stackLabels.map(lbl => {
    const srows = rows.filter(r => (r._stack || r.stack) === lbl);
    return {
      label: lbl,
      data: buckets.map(b => srows.filter(r => bin(r._history_coverage) === b).length),
      backgroundColor: stackColorForLabel(lbl) + "cc",
      borderRadius: 2,
    };
  });
  mkChart("chart-history-coverage", "bar", { labels: buckets, datasets }, commonOpts({
    scales: {
      x: { stacked: true, ticks: { color: th.text }, grid: { color: th.grid } },
      y: { stacked: true, ticks: { color: th.text }, grid: { color: th.grid } },
    },
  }));
}

// ══════════════════════════════════════════════════════════════════════════════
// SIDEBAR BUILDER
// ══════════════════════════════════════════════════════════════════════════════
function buildSidebar() {
  const sidebar = document.getElementById("compare-sidebar");
  if (!sidebar) return;
  const allStacks = stacks.map(s => s.label);

  // Pre-compute per-stack facets from REAL JS/TS columns (Go/Rust leave these empty,
  // so their "narrow by" details element won't render).
  const stackFacets = {};
  stacks.forEach(s => {
    const fwCount = new Map(); const cat = new Set();
    const eco = new Set();
    s.rows.forEach(r => {
      const fwList = (r.frameworks || "").trim();
      if (fwList) {
        fwList.split("|").flatMap(x => x.split(";")).map(x => x.trim()).filter(Boolean)
          .forEach(f => fwCount.set(f, (fwCount.get(f) || 0) + 1));
      }
      const catList = (r.categories || "").trim();
      if (catList) {
        catList.split("|").flatMap(x => x.split(";")).map(x => x.trim()).filter(Boolean)
          .forEach(c => cat.add(c));
      }
      const e = (r.ecosystem_type || "").trim().toLowerCase();
      if (e) eco.add(e);
    });
    const topFw = [...fwCount.entries()].sort((a, b) => b[1] - a[1]).slice(0, 10);
    stackFacets[s.label] = {
      frameworks: topFw,
      categories: [...cat].sort(),
      ecosystems: [...eco].sort(),
    };
  });

  // Discover top-level enum facets.
  const allEnrichedSample = stacks.flatMap(s => s.rows.slice(0, 4000).map(r => enrichRow(r)));
  const levelSet = new Set(allEnrichedSample.map(r => r._level).filter(Boolean));
  const primaryAgentCounts = {};
  allEnrichedSample.forEach(r => { if (r._primary_agent) primaryAgentCounts[r._primary_agent] = (primaryAgentCounts[r._primary_agent] || 0) + 1; });
  const topPrimaryAgents = Object.entries(primaryAgentCounts).sort((a,b) => b[1]-a[1]).slice(0, 12).map(([a]) => a);
  const hasArchivedData = allEnrichedSample.some(r => r._is_archived);
  const hasActiveData   = allEnrichedSample.some(r => r._is_active_90d);

  let html = "";

  // ── Stacks (with nested framework + ecosystem) ──────────────────────────
  html += `<div class="compare-filter-group"><h4>Stacks</h4>`;
  allStacks.forEach(lbl => {
    const checked = !filters.selectedStacks || filters.selectedStacks.has(lbl);
    const col = stackColorForLabel(lbl);
    const facets = stackFacets[lbl] || { frameworks: [], categories: [], ecosystems: [] };
    const sub = filters.perStackSub[lbl] || {};
    html += `<label class="compare-filter-row"><input type="checkbox" class="sf-stack" value="${escHtml(lbl)}"${checked ? " checked" : ""}><span class="compare-stack-dot" style="background:${col}"></span>${escHtml(lbl)}</label>`;
    const hasAny = facets.categories.length || facets.frameworks.length || facets.ecosystems.length;
    if (hasAny) {
      html += `<details class="compare-nested-group"><summary>↳ narrow by framework/scope/ecosystem</summary>`;
      if (facets.ecosystems.length) {
        html += `<div class="compare-nested-label">Ecosystem</div>`;
        facets.ecosystems.forEach(e => {
          const isSel = sub.ecosystem && sub.ecosystem.has(e);
          html += `<label class="compare-filter-row compare-nested-row"><input type="checkbox" class="sf-substack" data-stack="${escHtml(lbl)}" data-kind="ecosystem" value="${escHtml(e)}"${isSel ? " checked" : ""}> ${escHtml(e)}</label>`;
        });
      }
      if (facets.categories.length) {
        html += `<div class="compare-nested-label">Scope</div>`;
        facets.categories.forEach(c => {
          const isSel = sub.category && sub.category.has(c);
          html += `<label class="compare-filter-row compare-nested-row"><input type="checkbox" class="sf-substack" data-stack="${escHtml(lbl)}" data-kind="category" value="${escHtml(c)}"${isSel ? " checked" : ""}> ${escHtml(c)}</label>`;
        });
      }
      if (facets.frameworks.length) {
        html += `<div class="compare-nested-label">Framework <span class="muted">(top 10)</span></div>`;
        facets.frameworks.forEach(([f, n]) => {
          const isSel = sub.framework && sub.framework.has(f);
          html += `<label class="compare-filter-row compare-nested-row"><input type="checkbox" class="sf-substack" data-stack="${escHtml(lbl)}" data-kind="framework" value="${escHtml(f)}"${isSel ? " checked" : ""}> ${escHtml(f)} <span class="muted">(${n.toLocaleString()})</span></label>`;
        });
      }
      html += "</details>";
    }
  });
  html += "</div>";

  // ── Date range ─────────────────────────────────────────────────────────
  const months = [...new Set(stacks.flatMap(s => s.rows.map(r => getMonth(r)).filter(Boolean)))].sort();
  if (months.length >= 2) {
    html += `<div class="compare-filter-group"><h4>Date range</h4>
      <label class="compare-filter-row">From<select id="sf-date-from" class="field-input sf-date">`;
    months.forEach(m => { html += `<option value="${m}"${m === (filters.dateFrom || months[0]) ? " selected" : ""}>${m}</option>`; });
    html += `</select></label><label class="compare-filter-row">To<select id="sf-date-to" class="field-input sf-date">`;
    months.forEach(m => { html += `<option value="${m}"${m === (filters.dateTo || months[months.length - 1]) ? " selected" : ""}>${m}</option>`; });
    html += `</select></label></div>`;
  }

  // ── Adoption depth ─────────────────────────────────────────────────────
  if (levelSet.size > 1) {
    html += `<div class="compare-filter-group"><h4>Adoption depth</h4>`;
    ADOPTION_DEPTH_ORDER.forEach(lvl => {
      if (!levelSet.has(lvl)) return;
      const isSel = filters.adoptionLevels && filters.adoptionLevels.has(lvl);
      html += `<label class="compare-filter-row"><input type="checkbox" class="sf-level" value="${lvl}"${isSel ? " checked" : ""}>${lvl}</label>`;
    });
    html += `<p class="muted compare-filter-hint">Leave empty to include all levels.</p></div>`;
  }

  // ── Repo state (archived / active) ─────────────────────────────────────
  if (hasArchivedData || hasActiveData) {
    html += `<div class="compare-filter-group"><h4>Repo state</h4>`;
    if (hasArchivedData) {
      html += `<label class="compare-filter-row">Archived<select id="sf-archived" class="field-input">
        <option value="any"${filters.archived === "any" ? " selected" : ""}>Any</option>
        <option value="exclude"${filters.archived === "exclude" ? " selected" : ""}>Exclude</option>
        <option value="only"${filters.archived === "only" ? " selected" : ""}>Only</option>
      </select></label>`;
    }
    if (hasActiveData) {
      html += `<label class="compare-filter-row">Active &lt;90d<select id="sf-active90" class="field-input">
        <option value="any"${filters.active90 === "any" ? " selected" : ""}>Any</option>
        <option value="only"${filters.active90 === "only" ? " selected" : ""}>Only</option>
        <option value="exclude"${filters.active90 === "exclude" ? " selected" : ""}>Exclude</option>
      </select></label>`;
    }
    html += `</div>`;
  }

  // ── Primary agent family ───────────────────────────────────────────────
  if (topPrimaryAgents.length > 1) {
    html += `<div class="compare-filter-group"><h4>Primary agent family</h4><details class="compare-eco-group"><summary>${filters.primaryAgents && filters.primaryAgents.size ? filters.primaryAgents.size + " selected" : "any"}</summary>`;
    topPrimaryAgents.forEach(a => {
      const isSel = filters.primaryAgents && filters.primaryAgents.has(a);
      html += `<label class="compare-filter-row"><input type="checkbox" class="sf-primary" value="${escHtml(a)}"${isSel ? " checked" : ""}> ${escHtml(a)}</label>`;
    });
    html += `</details></div>`;
  }

  // ── Hide Claude (global agent exclusion) ───────────────────────────────
  html += `<div class="compare-filter-group"><h4>Agent exclusion</h4>
    <label class="compare-filter-row" title="Removes Claude from agent charts and treats Claude-only repos as non-adopted everywhere.">
      <input type="checkbox" id="sf-hide-claude"${filters.hideClaude ? " checked" : ""}> Hide Claude globally
    </label>
    <p class="muted" style="font-size:.75rem;margin:.25rem 0 0">Reveals the shape of adoption without the dominant agent. Time-series dates can't be perfectly re-attributed; repos whose only agent was Claude fall out naturally.</p>
    <label class="compare-filter-row" title="Removes the Generic 'unidentified AI' bucket from agent charts.">
      <input type="checkbox" id="sf-hide-generic"${filters.hideGeneric ? " checked" : ""}> Hide Generic
    </label>
    <p class="muted" style="font-size:.75rem;margin:.25rem 0 0">Generic marks repos where AI assistance was detected but the specific tool couldn't be identified (e.g. unlabelled commit trailers, AGENTS.md without a vendor name).</p>
  </div>`;

  // ── Min repos per country ──────────────────────────────────────────────
  html += `<div class="compare-filter-group"><h4>Min repos per country <span id="sf-mincountry-val">${filters.minCountry}</span></h4>
    <input type="range" id="sf-mincountry" min="1" max="50" value="${filters.minCountry}" class="compare-range">
  </div>`;

  // ── Chart sliders ──────────────────────────────────────────────────────
  html += `<div class="compare-filter-group"><h4>Chart controls</h4>
    <label class="compare-filter-row">Top agents <input type="range" id="sf-top-agents" min="3" max="15" value="${filters.topAgents}" class="compare-range"> <span id="sf-top-agents-val">${filters.topAgents}</span></label>
    <label class="compare-filter-row">Top countries <input type="range" id="sf-top-countries" min="5" max="20" value="${filters.topCountries}" class="compare-range"> <span id="sf-top-countries-val">${filters.topCountries}</span></label>
    <label class="compare-filter-row">Heatmap rows <input type="range" id="sf-heatmap-n" min="5" max="25" value="${filters.heatmapN}" class="compare-range"> <span id="sf-heatmap-n-val">${filters.heatmapN}</span></label>
    <label class="compare-filter-row">Bump rows <input type="range" id="sf-bump-n" min="4" max="20" value="${filters.bumpN}" class="compare-range"> <span id="sf-bump-n-val">${filters.bumpN}</span></label>
    <label class="compare-filter-row">Cumul. countries <input type="range" id="sf-cumul-n" min="3" max="20" value="${filters.cumulN}" class="compare-range"> <span id="sf-cumul-n-val">${filters.cumulN}</span></label>
    <label class="compare-filter-row">MENA min repos <input type="range" id="sf-mena-min" min="1" max="30" value="${filters.menaMin}" class="compare-range"> <span id="sf-mena-min-val">${filters.menaMin}</span></label>
  </div>`;

  sidebar.innerHTML = html;

  // ── Event wiring ────────────────────────────────────────────────────────
  sidebar.querySelectorAll(".sf-stack").forEach(cb => cb.addEventListener("change", () => {
    const checked = [...sidebar.querySelectorAll(".sf-stack:checked")].map(c => c.value);
    filters.selectedStacks = checked.length === allStacks.length ? null : new Set(checked);
    scheduleRender();
  }));
  sidebar.querySelectorAll(".sf-substack").forEach(cb => cb.addEventListener("change", () => {
    const stack = cb.dataset.stack, kind = cb.dataset.kind;
    const sub = filters.perStackSub[stack] = filters.perStackSub[stack] || {};
    sub[kind] = sub[kind] || new Set();
    if (cb.checked) sub[kind].add(cb.value); else sub[kind].delete(cb.value);
    if (sub[kind].size === 0) delete sub[kind];
    scheduleRender();
  }));
  sidebar.querySelectorAll(".sf-date").forEach(sel => sel.addEventListener("change", () => {
    const from = document.getElementById("sf-date-from"); const to = document.getElementById("sf-date-to");
    filters.dateFrom = from ? from.value : null;
    filters.dateTo   = to   ? to.value   : null;
    scheduleRender();
  }));
  sidebar.querySelectorAll(".sf-level").forEach(cb => cb.addEventListener("change", () => {
    const checked = [...sidebar.querySelectorAll(".sf-level:checked")].map(c => c.value);
    filters.adoptionLevels = checked.length ? new Set(checked) : null;
    scheduleRender();
  }));
  sidebar.querySelectorAll(".sf-primary").forEach(cb => cb.addEventListener("change", () => {
    const checked = [...sidebar.querySelectorAll(".sf-primary:checked")].map(c => c.value);
    filters.primaryAgents = checked.length ? new Set(checked) : null;
    scheduleRender();
  }));
  const hideClaudeEl = document.getElementById("sf-hide-claude");
  if (hideClaudeEl) hideClaudeEl.addEventListener("change", () => {
    filters.hideClaude = hideClaudeEl.checked;
    scheduleRender();
  });
  const hideGenericEl = document.getElementById("sf-hide-generic");
  if (hideGenericEl) hideGenericEl.addEventListener("change", () => {
    filters.hideGeneric = hideGenericEl.checked;
    scheduleRender();
  });
  const archEl = document.getElementById("sf-archived");
  if (archEl) archEl.addEventListener("change", () => { filters.archived = archEl.value; scheduleRender(); });
  const actEl = document.getElementById("sf-active90");
  if (actEl) actEl.addEventListener("change", () => { filters.active90 = actEl.value; scheduleRender(); });
  const mcSlider = document.getElementById("sf-mincountry");
  if (mcSlider) mcSlider.addEventListener("input", () => {
    filters.minCountry = parseInt(mcSlider.value); document.getElementById("sf-mincountry-val").textContent = filters.minCountry; scheduleRender();
  });
  [["sf-top-agents","topAgents"],["sf-top-countries","topCountries"],["sf-heatmap-n","heatmapN"],["sf-bump-n","bumpN"],["sf-cumul-n","cumulN"],["sf-mena-min","menaMin"]].forEach(([id, key]) => {
    const el = document.getElementById(id); if (!el) return;
    el.addEventListener("input", () => { filters[key] = parseInt(el.value); document.getElementById(id + "-val").textContent = filters[key]; scheduleRender(); });
  });
}

function escHtml(s) { return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;"); }

// ── Active tab tracking ────────────────────────────────────────────────────────
let activeTab = "overview";
// Version bumps every time the dataset or filters change. Each tab records the
// version it was last rendered at; if the user re-visits a tab with the same
// version, we skip the render entirely — Chart.js canvases keep their bitmaps
// across visibility toggles, so the charts are already on screen.
let _dataVersion = 0;
const _tabRenderedVersion = {};  // tabId -> version at last render
function bumpDataVersion() { _dataVersion += 1; }

async function renderActiveTab() {
  invalidateFilteredRowsCache();
  renderHideClaudeBanner();
  if (activeTab === "overview")        renderOverview();
  else if (activeTab === "agents")     await renderAgents();
  else if (activeTab === "geography")  await renderGeography();
  else if (activeTab === "time")       await renderTimeSeries();
  else if (activeTab === "size")       renderSize();
  else if (activeTab === "depth")      await renderDepth();
  _tabRenderedVersion[activeTab] = _dataVersion;
  // Attach per-chart PNG download + normalize + info toggles (idempotent).
  requestAnimationFrame(() => { attachDownloadButtons(); attachNormalizeButtons(); attachInfoButtons(); attach3DToggleButtons(); closeInfoPop(); });
}
function renderHideClaudeBanner() {
  const host = document.getElementById("compare-dashboard");
  if (!host) return;
  let banner = document.getElementById("hide-claude-banner");
  if (filters.hideClaude) {
    if (!banner) {
      banner = document.createElement("div");
      banner.id = "hide-claude-banner";
      banner.style.cssText = "background:#fff3cd;border:1px solid #ffd54f;color:#6b4e00;padding:.5rem .75rem;margin:0 0 1rem;border-radius:4px;font-size:.85rem";
      banner.innerHTML = `<strong>Claude excluded.</strong> Agent charts omit Claude; repos whose only agent was Claude are treated as non-adopted. Time-series dates use the original first-signal (slight fuzziness on Claude-then-other repos).`;
      host.insertBefore(banner, host.firstChild);
    }
  } else if (banner) {
    banner.remove();
  }
}
let _renderTimer = null;
let _pendingScheduledRender = false;
function scheduleRender() {
  bumpDataVersion();  // Filter mutation invalidates every tab's cache.
  if (_renderTimer) clearTimeout(_renderTimer);
  if (!_pendingScheduledRender) {
    _pendingScheduledRender = true;
    showLoader("Updating charts…");
  }
  _renderTimer = setTimeout(async () => {
    _renderTimer = null;
    try { await renderActiveTab(); }
    finally {
      _pendingScheduledRender = false;
      requestAnimationFrame(() => setTimeout(hideLoader, 0));
    }
  }, 200);
}

function renderAll() {
  const dash = document.getElementById("compare-dashboard");
  dash.hidden = false;
  document.getElementById("compare-empty").hidden = true;
  const panel = document.getElementById("tab-" + activeTab);
  if (panel) panel.style.visibility = "hidden";
  showLoader("Rendering dashboard…", { immediate: true });
  requestAnimationFrame(() => {
    setTimeout(async () => {
      try {
        buildSidebar();
        await renderActiveTab();
      } finally {
        requestAnimationFrame(() => {
          if (panel) panel.style.visibility = "";
          hideLoader();
        });
      }
    }, 0);
  });
}

// ══════════════════════════════════════════════════════════════════════════════
// STACK TABLE
// ══════════════════════════════════════════════════════════════════════════════
function buildStackRow(idx) {
  const s = stacks[idx];
  const total = s.rows.length;
  const agentic = s.rows.filter(r => String(r.agentic_present || "").trim().toLowerCase() === "true").length;
  const ci = wilsonCI(agentic, total);
  const tr = document.createElement("tr");
  tr.dataset.idx = idx;
  const downloadCell = s.source === "detection"
    ? `<button class="button ghost compare-download" data-idx="${idx}" title="Download CSV with chosen columns" aria-label="Download CSV for ${escHtml(s.label)}">⬇ CSV</button>`
    : "";
  tr.innerHTML = `
    <td><span class="compare-stack-dot" style="background:${stackColorForLabel(s.label)}"></span>${escHtml(s.filename)}</td>
    <td><input class="field-input compare-label-input" type="text" value="${escHtml(s.label)}" data-idx="${idx}" aria-label="Stack label"></td>
    <td>${total.toLocaleString()}</td>
    <td>${agentic.toLocaleString()}</td>
    <td>${pct(ci.mid)}</td>
    <td class="compare-download-cell">${downloadCell}</td>
    <td><button class="button ghost compare-remove" data-idx="${idx}" aria-label="Remove ${escHtml(s.label)}">✕</button></td>`;
  return tr;
}

function refreshStackTable() {
  bumpDataVersion();  // Any stack list change invalidates cached tab renders.
  const tbody = document.getElementById("compare-stacks-tbody");
  if (!tbody) return;
  tbody.innerHTML = "";
  stacks.forEach((_, i) => tbody.appendChild(buildStackRow(i)));
  document.getElementById("compare-stacks").hidden = stacks.length === 0;
  if (stacks.length) renderAll();
}

// ── File parsing ───────────────────────────────────────────────────────────────
function parseCSV(file) {
  return new Promise((resolve, reject) => {
    Papa.parse(file, { header: true, skipEmptyLines: true, complete: r => resolve(r.data), error: reject });
  });
}
function inferLabel(rows, filename) {
  const counts = {};
  rows.forEach(r => { const s = (r.stack || "").trim(); if (s) counts[s] = (counts[s] || 0) + 1; });
  const best = Object.entries(counts).sort((a, b) => b[1] - a[1])[0];
  return best ? best[0] : filename.replace(/\.csv$/i, "");
}

async function addFiles(files) {
  if (!files || !files.length) return;
  const label = files.length === 1 ? `Parsing ${files[0].name}…` : `Parsing ${files.length} datasets…`;
  showLoader(label);
  try {
    for (const file of files) {
      _setLoaderLabel(`Parsing ${file.name}`);
      const rows = await parseCSV(file);
      if (!rows.length) continue;
      const inferred = inferLabel(rows, file.name);
      const enriched = rows.map(enrichRow);
      stacks.push({ filename: file.name, label: inferred, rows, enriched });
    }
    refreshStackTable();
    persistStacks();
  } finally {
    hideLoader();
  }
}
function removeStack(idx) {
  stacks.splice(idx, 1);
  if (stacks.length === 0) {
    Object.keys(charts).forEach(k => { try { charts[k].destroy(); } catch (_) {} delete charts[k]; });
    document.getElementById("compare-dashboard").hidden = true;
    document.getElementById("compare-empty").hidden = false;
  }
  refreshStackTable();
  persistStacks();
}
function clearAllStacks() {
  if (!stacks.length) return;
  if (!confirm("Remove all uploaded datasets?")) return;
  stacks.splice(0, stacks.length);
  Object.keys(charts).forEach(k => { try { charts[k].destroy(); } catch (_) {} delete charts[k]; });
  document.getElementById("compare-dashboard").hidden = true;
  document.getElementById("compare-empty").hidden = false;
  refreshStackTable();
  persistStacks();
}

// ══════════════════════════════════════════════════════════════════════════════
// COLUMN PICKER MODAL (for detection CSV download)
// ══════════════════════════════════════════════════════════════════════════════
(function injectColumnPickerStyles() {
  if (document.getElementById("gc-colpicker-style")) return;
  const s = document.createElement("style");
  s.id = "gc-colpicker-style";
  s.textContent = `
    .gc-colpicker-overlay{position:fixed;inset:0;background:rgba(10,12,16,.55);z-index:9998;display:flex;align-items:center;justify-content:center}
    .gc-colpicker{background:var(--panel-bg,#1a1d22);color:var(--text,#e8eaee);border:1px solid var(--border,#2a2e35);border-radius:8px;width:min(880px,92vw);max-height:88vh;display:flex;flex-direction:column;box-shadow:0 20px 60px rgba(0,0,0,.5);font-family:inherit}
    .gc-colpicker-head{display:flex;align-items:center;justify-content:space-between;padding:.9rem 1.1rem;border-bottom:1px solid var(--border,#2a2e35)}
    .gc-colpicker-head h3{margin:0;font-size:1rem;font-weight:600}
    .gc-colpicker-close{background:transparent;border:0;color:inherit;font-size:1.1rem;cursor:pointer;padding:.25rem .5rem;line-height:1;opacity:.75}
    .gc-colpicker-close:hover{opacity:1}
    .gc-colpicker-body{display:grid;grid-template-columns:1fr auto 1fr auto;gap:.6rem;padding:1rem;flex:1;min-height:0}
    .gc-colpicker-pane{display:flex;flex-direction:column;min-height:0}
    .gc-colpicker-pane > label{font-size:.75rem;text-transform:uppercase;letter-spacing:.06em;opacity:.7;margin-bottom:.3rem}
    .gc-colpicker-list{flex:1;min-height:260px;max-height:50vh;overflow-y:auto;background:var(--input-bg,#0f1115);border:1px solid var(--border,#2a2e35);border-radius:4px;padding:.25rem;list-style:none;margin:0}
    .gc-colpicker-list li{padding:.3rem .5rem;cursor:pointer;border-radius:3px;font-size:.85rem;user-select:none}
    .gc-colpicker-list li:hover{background:rgba(255,255,255,.05)}
    .gc-colpicker-list li.selected{background:#2b6cb0;color:#fff}
    .gc-colpicker-arrows{display:flex;flex-direction:column;justify-content:center;gap:.3rem}
    .gc-colpicker-arrows button{background:var(--input-bg,#0f1115);border:1px solid var(--border,#2a2e35);color:inherit;border-radius:4px;padding:.3rem .6rem;cursor:pointer;font-size:.9rem;min-width:40px}
    .gc-colpicker-arrows button:hover:not(:disabled){background:rgba(255,255,255,.08)}
    .gc-colpicker-arrows button:disabled{opacity:.35;cursor:not-allowed}
    .gc-colpicker-foot{display:flex;align-items:center;justify-content:space-between;padding:.75rem 1.1rem;border-top:1px solid var(--border,#2a2e35);gap:.5rem;flex-wrap:wrap}
    .gc-colpicker-foot .gc-colpicker-count{opacity:.7;font-size:.8rem}
    .gc-colpicker-foot-actions{display:flex;gap:.5rem;margin-left:auto}
  `;
  document.head.appendChild(s);
})();

function openColumnPicker(allCols, initialSelected, { title = "Choose columns for download" } = {}) {
  return new Promise((resolve) => {
    const selectedCols = (initialSelected && initialSelected.length ? initialSelected : allCols.slice());
    const availableCols = allCols.filter(c => !selectedCols.includes(c));

    const overlay = document.createElement("div");
    overlay.className = "gc-colpicker-overlay";
    overlay.innerHTML = `
      <div class="gc-colpicker" role="dialog" aria-modal="true" aria-label="${title}">
        <div class="gc-colpicker-head">
          <h3>${title}</h3>
          <button class="gc-colpicker-close" aria-label="Close">✕</button>
        </div>
        <div class="gc-colpicker-body">
          <div class="gc-colpicker-pane"><label>Available</label><ul class="gc-colpicker-list" data-side="avail"></ul></div>
          <div class="gc-colpicker-arrows" data-role="transfer">
            <button data-act="all-right" title="Move all to selected">»</button>
            <button data-act="right"     title="Move selected to right">›</button>
            <button data-act="left"      title="Move selected to left">‹</button>
            <button data-act="all-left"  title="Move all to available">«</button>
          </div>
          <div class="gc-colpicker-pane"><label>Selected (order used in CSV)</label><ul class="gc-colpicker-list" data-side="sel"></ul></div>
          <div class="gc-colpicker-arrows" data-role="reorder">
            <button data-act="top"    title="Move to top">⤒</button>
            <button data-act="up"     title="Move up">↑</button>
            <button data-act="down"   title="Move down">↓</button>
            <button data-act="bottom" title="Move to bottom">⤓</button>
          </div>
        </div>
        <div class="gc-colpicker-foot">
          <button class="button ghost" data-act="reset">Reset to all columns</button>
          <span class="gc-colpicker-count"></span>
          <div class="gc-colpicker-foot-actions">
            <button class="button ghost" data-act="cancel">Cancel</button>
            <button class="button" data-act="ok">Download CSV</button>
          </div>
        </div>
      </div>`;
    document.body.appendChild(overlay);

    const availUl = overlay.querySelector('[data-side="avail"]');
    const selUl   = overlay.querySelector('[data-side="sel"]');
    const countEl = overlay.querySelector(".gc-colpicker-count");
    const highlight = { avail: new Set(), sel: new Set() };

    function render() {
      const renderOne = (ul, cols, side) => {
        ul.innerHTML = "";
        cols.forEach(col => {
          const li = document.createElement("li");
          li.textContent = col;
          li.dataset.col = col;
          if (highlight[side].has(col)) li.classList.add("selected");
          li.addEventListener("click", (ev) => {
            if (ev.shiftKey || ev.metaKey || ev.ctrlKey) {
              highlight[side].has(col) ? highlight[side].delete(col) : highlight[side].add(col);
            } else {
              highlight[side].clear();
              highlight[side].add(col);
            }
            render();
          });
          li.addEventListener("dblclick", () => {
            if (side === "avail") move(availableCols, selectedCols, [col]);
            else move(selectedCols, availableCols, [col]);
            highlight.avail.clear(); highlight.sel.clear();
            render();
          });
          ul.appendChild(li);
        });
      };
      renderOne(availUl, availableCols, "avail");
      renderOne(selUl, selectedCols, "sel");
      countEl.textContent = `${selectedCols.length} of ${allCols.length} columns selected`;
    }

    function move(from, to, cols) {
      cols.forEach(c => {
        const i = from.indexOf(c); if (i >= 0) from.splice(i, 1);
        if (!to.includes(c)) to.push(c);
      });
    }

    overlay.querySelector('[data-role="transfer"]').addEventListener("click", (ev) => {
      const b = ev.target.closest("button"); if (!b) return;
      const act = b.dataset.act;
      if (act === "right") { move(availableCols, selectedCols, [...highlight.avail]); highlight.avail.clear(); }
      else if (act === "left") { move(selectedCols, availableCols, [...highlight.sel]); highlight.sel.clear(); }
      else if (act === "all-right") { move(availableCols, selectedCols, availableCols.slice()); highlight.avail.clear(); }
      else if (act === "all-left") { move(selectedCols, availableCols, selectedCols.slice()); highlight.sel.clear(); }
      render();
    });

    overlay.querySelector('[data-role="reorder"]').addEventListener("click", (ev) => {
      const b = ev.target.closest("button"); if (!b) return;
      const act = b.dataset.act;
      const picked = [...highlight.sel];
      if (!picked.length) return;
      const idxs = picked.map(c => selectedCols.indexOf(c)).filter(i => i >= 0).sort((a,b) => a - b);
      if (act === "up") {
        for (const i of idxs) if (i > 0 && !idxs.includes(i-1)) {
          [selectedCols[i-1], selectedCols[i]] = [selectedCols[i], selectedCols[i-1]];
        }
      } else if (act === "down") {
        for (const i of idxs.slice().reverse()) if (i < selectedCols.length - 1 && !idxs.includes(i+1)) {
          [selectedCols[i+1], selectedCols[i]] = [selectedCols[i], selectedCols[i+1]];
        }
      } else if (act === "top") {
        const keep = selectedCols.filter(c => !picked.includes(c));
        selectedCols.splice(0, selectedCols.length, ...picked, ...keep);
      } else if (act === "bottom") {
        const keep = selectedCols.filter(c => !picked.includes(c));
        selectedCols.splice(0, selectedCols.length, ...keep, ...picked);
      }
      render();
    });

    function close(result) {
      document.removeEventListener("keydown", onKey);
      overlay.remove();
      resolve(result);
    }
    function onKey(e) { if (e.key === "Escape") close(null); }
    document.addEventListener("keydown", onKey);

    overlay.querySelector('[data-act="cancel"]').addEventListener("click", () => close(null));
    overlay.querySelector('.gc-colpicker-close').addEventListener("click", () => close(null));
    overlay.querySelector('[data-act="reset"]').addEventListener("click", () => {
      selectedCols.splice(0, selectedCols.length, ...allCols);
      availableCols.splice(0, availableCols.length);
      highlight.avail.clear(); highlight.sel.clear();
      render();
    });
    overlay.querySelector('[data-act="ok"]').addEventListener("click", () => {
      if (!selectedCols.length) { alert("Pick at least one column."); return; }
      close(selectedCols.slice());
    });
    overlay.addEventListener("click", (ev) => { if (ev.target === overlay) close(null); });

    render();
  });
}

function downloadStackAsCSV(stack, columns) {
  const csv = Papa.unparse({
    fields: columns,
    data: stack.rows.map(r => columns.map(c => (r[c] == null ? "" : r[c]))),
  });
  const safeLabel = (stack.label || stack.filename || "detection").replace(/[^a-zA-Z0-9._-]+/g, "-");
  const name = `${safeLabel}_custom.csv`;
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function handleStackDownload(idx) {
  const s = stacks[idx];
  if (!s || !s.rows || !s.rows.length) return;
  const allCols = Object.keys(s.rows[0] || {});
  const chosen = await openColumnPicker(allCols, s._lastExportCols || allCols);
  if (!chosen) return;
  s._lastExportCols = chosen;
  downloadStackAsCSV(s, chosen);
}

// ══════════════════════════════════════════════════════════════════════════════
// DRILL-DOWN DRAWER (click any chart element or KPI tile → repo list)
// ══════════════════════════════════════════════════════════════════════════════
const DRILL_CAP = 500;
const DRILL_COLS = [
  { key: "full_name",         label: "Repo",         isLink: true },
  { key: "_stack",            label: "Stack" },
  { key: "_primary_agent",    label: "Primary agent" },
  { key: "_first_signal_at",  label: "First signal" },
  { key: "commit_ratio",      label: "Commit ratio", fmt: v => { const n = parseFloat(v); return Number.isFinite(n) ? n.toFixed(3) : ""; } },
  { key: "agentic_present",   label: "Agentic" },
];
let _drillLastRows = [];

function _drillPickVal(row, key) {
  if (key in row) return row[key];
  if (key === "_stack") return row._stack || row.stack || "";
  return "";
}

function _escHtml(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

let _drillCharts = [];
function _destroyDrillCharts() {
  _drillCharts.forEach(c => { try { c.destroy(); } catch (_) {} });
  _drillCharts = [];
}

function openDrillDrawer({ title, subtitle, rows, body }) {
  const drawer = document.getElementById("gc-drill-drawer");
  const backdrop = document.getElementById("gc-drill-backdrop");
  const titleEl = document.getElementById("gc-drill-title");
  const subEl = document.getElementById("gc-drill-subtitle");
  const bodyEl = document.getElementById("gc-drill-body");
  const countEl = document.getElementById("gc-drill-count");
  if (!drawer || !bodyEl) return;

  _destroyDrillCharts();
  _drillLastRows = rows || [];
  titleEl.textContent = title || "Repos";
  subEl.textContent = subtitle || "";

  if (typeof body === "function") {
    bodyEl.innerHTML = "";
    body(bodyEl, rows);
    countEl.textContent = rows && rows.length
      ? `${rows.length.toLocaleString()} repo${rows.length === 1 ? "" : "s"} behind this slice`
      : "";
  } else if (!rows || !rows.length) {
    bodyEl.innerHTML = `<div class="gc-drill-empty">No repos matched this slice.</div>`;
    countEl.textContent = "0 repos";
  } else {
    const shown = rows.slice(0, DRILL_CAP);
    const head = `<tr>${DRILL_COLS.map(c => `<th>${_escHtml(c.label)}</th>`).join("")}</tr>`;
    const bodyRows = shown.map(r => {
      const tds = DRILL_COLS.map(c => {
        const raw = _drillPickVal(r, c.key);
        const v = c.fmt ? c.fmt(raw) : (raw == null ? "" : String(raw));
        if (c.isLink && v) {
          return `<td><a href="https://github.com/${_escHtml(v)}" target="_blank" rel="noopener">${_escHtml(v)}</a></td>`;
        }
        return `<td>${_escHtml(v)}</td>`;
      }).join("");
      return `<tr>${tds}</tr>`;
    }).join("");
    const more = rows.length > DRILL_CAP
      ? `<div class="gc-drill-more">+ ${(rows.length - DRILL_CAP).toLocaleString()} more rows not shown — use Download CSV for the full set</div>`
      : "";
    bodyEl.innerHTML = `<table><thead>${head}</thead><tbody>${bodyRows}</tbody></table>${more}`;
    countEl.textContent = `${rows.length.toLocaleString()} repo${rows.length === 1 ? "" : "s"}` +
      (rows.length > DRILL_CAP ? ` (showing first ${DRILL_CAP.toLocaleString()})` : "");
  }

  backdrop.hidden = false;
  drawer.hidden = false;
  drawer.setAttribute("aria-hidden", "false");
  requestAnimationFrame(() => drawer.setAttribute("aria-hidden", "false"));
}

// ── Drawer body renderers ────────────────────────────────────────────────────
function _drillMiniChart(canvasId, type, data, options) {
  const canvas = document.getElementById(canvasId);
  if (!canvas || typeof Chart === "undefined") return;
  const c = new Chart(canvas, { type, data, options });
  _drillCharts.push(c);
}

function _drillRepoCard(r) {
  const fn = (r.full_name || "").trim();
  const commits = parseFloat(r.commits);
  const cr = parseFloat(r.commit_ratio);
  const agents = (r._agents || []).slice(0, 3).join(", ");
  return `<a class="gc-drill-card" href="https://github.com/${_escHtml(fn)}" target="_blank" rel="noopener">
    <div class="gc-drill-card-name">${_escHtml(fn)}</div>
    <div class="gc-drill-card-meta">
      <span>${_escHtml(r._stack || r.stack || "")}</span>
      ${Number.isFinite(commits) ? `<span>${commits.toLocaleString()} commits</span>` : ""}
      ${Number.isFinite(cr) ? `<span>${(cr * 100).toFixed(1)}% AI-authored</span>` : ""}
      ${r._first_signal_at ? `<span>signal ${_escHtml(r._first_signal_at.slice(0,10))}</span>` : ""}
    </div>
    ${agents ? `<div class="gc-drill-card-agents">${_escHtml(agents)}</div>` : ""}
  </a>`;
}

function renderKpiDrawerBody(host, rows) {
  if (!rows || !rows.length) {
    host.innerHTML = `<div class="gc-drill-empty">No repos matched this slice.</div>`;
    return;
  }
  // Group by stack
  const byStack = {};
  rows.forEach(r => { const s = r._stack || r.stack || "?"; byStack[s] = (byStack[s] || 0) + 1; });
  const stackLabels = Object.keys(byStack).sort((a, b) => byStack[b] - byStack[a]);
  // Top primary agent
  const byAgent = {};
  rows.forEach(r => { if (r._primary_agent) byAgent[r._primary_agent] = (byAgent[r._primary_agent] || 0) + 1; });
  const topAgents = Object.entries(byAgent).sort((a, b) => b[1] - a[1]).slice(0, 8);
  // Quarterly histogram of first_signal_at
  const byQuarter = {};
  rows.forEach(r => { const q = _quarterKey(r._first_signal_at); if (q) byQuarter[q] = (byQuarter[q] || 0) + 1; });
  const quarters = Object.keys(byQuarter).sort();
  // Top 20 repos by commits
  const topRepos = rows.slice().sort((a, b) => (parseFloat(b.commits) || 0) - (parseFloat(a.commits) || 0)).slice(0, 20);

  host.innerHTML = `
    <div class="gc-drill-section">
      <h4>By stack</h4>
      <div class="gc-drill-canvas-wrap" style="height:180px"><canvas id="gc-drill-mc-stack"></canvas></div>
    </div>
    <div class="gc-drill-section">
      <h4>Top primary agents</h4>
      <div class="gc-drill-canvas-wrap" style="height:${Math.max(120, topAgents.length * 28)}px"><canvas id="gc-drill-mc-agents"></canvas></div>
    </div>
    <div class="gc-drill-section">
      <h4>First signal — by quarter</h4>
      <div class="gc-drill-canvas-wrap" style="height:160px"><canvas id="gc-drill-mc-time"></canvas></div>
    </div>
    <div class="gc-drill-section">
      <h4>Top 20 repos by commits <span class="muted">(click to open on GitHub)</span></h4>
      <div class="gc-drill-cards">${topRepos.map(_drillRepoCard).join("")}</div>
    </div>`;

  const th = getTheme();
  _drillMiniChart("gc-drill-mc-stack", "doughnut", {
    labels: stackLabels,
    datasets: [{ data: stackLabels.map(l => byStack[l]), backgroundColor: stackLabels.map(l => stackColorForLabel(l)), borderWidth: 0 }],
  }, { responsive: true, maintainAspectRatio: false, plugins: { legend: { position: "right", labels: { color: th.text, font: { size: 11 } } } } });

  if (topAgents.length) {
    _drillMiniChart("gc-drill-mc-agents", "bar", {
      labels: topAgents.map(([a]) => a),
      datasets: [{ data: topAgents.map(([,n]) => n), backgroundColor: "#1d3557cc", borderRadius: 2 }],
    }, { responsive: true, maintainAspectRatio: false, indexAxis: "y", plugins: { legend: { display: false } }, scales: { x: { ticks: { color: th.text }, grid: { color: th.grid } }, y: { ticks: { color: th.text }, grid: { display: false } } } });
  }

  if (quarters.length) {
    _drillMiniChart("gc-drill-mc-time", "bar", {
      labels: quarters,
      datasets: [{ data: quarters.map(q => byQuarter[q]), backgroundColor: "#457b9dcc", borderRadius: 2 }],
    }, { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } }, scales: { x: { ticks: { color: th.text, maxRotation: 45 }, grid: { color: th.grid } }, y: { ticks: { color: th.text }, grid: { color: th.grid } } } });
  }
}

function renderDebutDrawerBody(host, rows, ctx) {
  if (!rows || !rows.length) {
    host.innerHTML = `<div class="gc-drill-empty">No agentic repos matched this slice.</div>`;
    return;
  }
  const times = rows.map(r => _msFromIso(r._first_signal_at)).filter(v => v != null);
  const [p0, p10, p50] = _percentilesOf(times, [0, 10, 50]);
  // Earliest 10 pioneers
  const pioneers = rows.slice().filter(r => r._first_signal_at).sort((a, b) => a._first_signal_at.localeCompare(b._first_signal_at)).slice(0, 10);
  // Channels fired counts
  const byChannel = {};
  rows.forEach(r => (r._channels_fired || []).forEach(c => { if (c) byChannel[c] = (byChannel[c] || 0) + 1; }));
  const chanRows = Object.entries(byChannel).sort((a, b) => b[1] - a[1]);
  // Top 5 countries
  const byCountry = {};
  rows.forEach(r => { if (r._country) byCountry[r._country] = (byCountry[r._country] || 0) + 1; });
  const topCountries = Object.entries(byCountry).sort((a, b) => b[1] - a[1]).slice(0, 5);

  host.innerHTML = `
    <div class="gc-drill-section">
      <h4>Adoption timeline (${rows.length.toLocaleString()} repos)</h4>
      <div class="gc-drill-timeline">
        <div class="gc-drill-stat"><span class="gc-drill-stat-lbl">P0 earliest</span><span class="gc-drill-stat-val">${_fmtDateShort(p0)}</span></div>
        <div class="gc-drill-stat"><span class="gc-drill-stat-lbl">P10</span><span class="gc-drill-stat-val">${_fmtDateShort(p10)}</span></div>
        <div class="gc-drill-stat"><span class="gc-drill-stat-lbl">Median (P50)</span><span class="gc-drill-stat-val">${_fmtDateShort(p50)}</span></div>
      </div>
    </div>
    <div class="gc-drill-section">
      <h4>Earliest 10 pioneers</h4>
      <div class="gc-drill-cards">${pioneers.map(_drillRepoCard).join("")}</div>
    </div>
    ${chanRows.length ? `<div class="gc-drill-section">
      <h4>Detection channels fired</h4>
      <div class="gc-drill-canvas-wrap" style="height:${Math.max(120, chanRows.length * 26)}px"><canvas id="gc-drill-mc-chan"></canvas></div>
    </div>` : ""}
    ${topCountries.length ? `<div class="gc-drill-section">
      <h4>Top 5 countries</h4>
      <div class="gc-drill-canvas-wrap" style="height:${Math.max(120, topCountries.length * 28)}px"><canvas id="gc-drill-mc-country"></canvas></div>
    </div>` : ""}`;

  const th = getTheme();
  if (chanRows.length) {
    _drillMiniChart("gc-drill-mc-chan", "bar", {
      labels: chanRows.map(([c]) => c),
      datasets: [{ data: chanRows.map(([,n]) => n), backgroundColor: "#2a9d8fcc", borderRadius: 2 }],
    }, { responsive: true, maintainAspectRatio: false, indexAxis: "y", plugins: { legend: { display: false } }, scales: { x: { ticks: { color: th.text }, grid: { color: th.grid } }, y: { ticks: { color: th.text }, grid: { display: false } } } });
  }
  if (topCountries.length) {
    _drillMiniChart("gc-drill-mc-country", "bar", {
      labels: topCountries.map(([c]) => c),
      datasets: [{ data: topCountries.map(([,n]) => n), backgroundColor: "#e9c46acc", borderRadius: 2 }],
    }, { responsive: true, maintainAspectRatio: false, indexAxis: "y", plugins: { legend: { display: false } }, scales: { x: { ticks: { color: th.text }, grid: { color: th.grid } }, y: { ticks: { color: th.text }, grid: { display: false } } } });
  }
}

function renderPioneerDrawerBody(host, rows, ctx) {
  const r = (rows && rows[0]) || null;
  if (!r) { host.innerHTML = `<div class="gc-drill-empty">Pioneer repo not found.</div>`; return; }
  const fn = (r.full_name || "").trim();
  const createdMs = _msFromIso(r._repo_created_at);
  const signalMs  = _msFromIso(r._first_signal_at);
  const gapDays   = (createdMs != null && signalMs != null) ? Math.round((signalMs - createdMs) / 86400000) : null;
  const commits = parseFloat(r.commits);
  const stars   = parseFloat(r.stars);
  const sizeKb  = parseFloat(r.size_kb);
  const cr      = parseFloat(r.commit_ratio);
  const agents  = (r._agents || []).filter(a => a !== "Generic");
  const channels = (r._channels_fired || []).filter(Boolean);
  const cats    = (r._categories || []).filter(Boolean);
  const fws     = (r._frameworks || []).filter(Boolean);

  const factCell = (lbl, val) => `<div class="gc-drill-fact"><span class="gc-drill-fact-lbl">${lbl}</span><span class="gc-drill-fact-val">${val}</span></div>`;
  const chip = s => `<span class="gc-drill-chip">${_escHtml(s)}</span>`;

  host.innerHTML = `
    <div class="gc-drill-hero">
      <a class="gc-drill-hero-title" href="https://github.com/${_escHtml(fn)}" target="_blank" rel="noopener">${_escHtml(fn)} ↗</a>
      <div class="gc-drill-hero-ctx">${_escHtml((ctx && ctx.stack) || r._stack || r.stack || "")} ${ctx && ctx.agent ? "— " + _escHtml(ctx.agent) : ""}</div>
    </div>
    <div class="gc-drill-dates">
      <div class="gc-drill-date-tile">
        <span class="gc-drill-date-lbl">Repo created</span>
        <span class="gc-drill-date-val">${_fmtDateShort(createdMs)}</span>
      </div>
      <div class="gc-drill-gap">${gapDays != null ? `Gap: <strong>${gapDays.toLocaleString()} days</strong>` : ""}</div>
      <div class="gc-drill-date-tile">
        <span class="gc-drill-date-lbl">First signal</span>
        <span class="gc-drill-date-val">${_fmtDateShort(signalMs)}</span>
      </div>
    </div>
    <div class="gc-drill-section">
      <h4>Repo facts</h4>
      <div class="gc-drill-facts">
        ${factCell("Stars", Number.isFinite(stars) ? stars.toLocaleString() : "—")}
        ${factCell("Commits", Number.isFinite(commits) ? commits.toLocaleString() : "—")}
        ${factCell("Size (KB)", Number.isFinite(sizeKb) ? sizeKb.toLocaleString() : "—")}
        ${factCell("Country", _escHtml(r._country || "—"))}
        ${factCell("License", _escHtml(r._license_spdx || "—"))}
        ${factCell("Commit ratio", Number.isFinite(cr) ? (cr * 100).toFixed(1) + "%" : "—")}
        ${factCell("Archived", r._is_archived ? "Yes" : "No")}
        ${factCell("Active &lt;90d", r._is_active_90d ? "Yes" : "No")}
        ${factCell("AGENTS.md", r._has_agents_md ? "Yes" : "No")}
      </div>
    </div>
    ${agents.length ? `<div class="gc-drill-section">
      <h4>Agents detected</h4>
      <div class="gc-drill-chips">${agents.map(chip).join("")}</div>
    </div>` : ""}
    ${channels.length ? `<div class="gc-drill-section">
      <h4>Channels fired</h4>
      <div class="gc-drill-chips">${channels.map(chip).join("")}</div>
    </div>` : ""}
    ${(cats.length || fws.length) ? `<div class="gc-drill-section">
      <h4>Scope / frameworks</h4>
      <div class="gc-drill-chips">${[...cats, ...fws].map(chip).join("")}</div>
    </div>` : ""}
    <div class="gc-drill-section">
      <a class="button" href="https://github.com/${_escHtml(fn)}" target="_blank" rel="noopener">Open on GitHub ↗</a>
    </div>`;
}

function renderCountriesInBucketBody(host, rows, ctx) {
  const list = (rows || []).slice();
  if (!list.length) { host.innerHTML = `<div class="gc-drill-empty">No countries in this bucket.</div>`; return; }
  const th = getTheme();
  const totalRepos = list.reduce((s, x) => s + x.n, 0);
  const totalAdopt = list.reduce((s, x) => s + x.adopted, 0);
  const avgRate = totalRepos ? (totalAdopt / totalRepos * 100) : 0;
  const top = list.slice(0, 25);
  const canvasId = "gc-drill-countries-bar";

  const rowHtml = top.map(x => `
    <div class="gc-drill-fact">
      <span class="gc-drill-fact-lbl">${_escHtml(x.country)}</span>
      <span class="gc-drill-fact-val">${x.rate.toFixed(1)}% · n=${x.n.toLocaleString()}</span>
    </div>`).join("");

  host.innerHTML = `
    <div class="gc-drill-section">
      <div class="gc-drill-timeline">
        <div class="gc-drill-stat"><span class="gc-drill-stat-lbl">Countries</span><span class="gc-drill-stat-val">${list.length.toLocaleString()}</span></div>
        <div class="gc-drill-stat"><span class="gc-drill-stat-lbl">Repos</span><span class="gc-drill-stat-val">${totalRepos.toLocaleString()}</span></div>
        <div class="gc-drill-stat"><span class="gc-drill-stat-lbl">Bucket adoption</span><span class="gc-drill-stat-val">${avgRate.toFixed(1)}%</span></div>
      </div>
    </div>
    <div class="gc-drill-section">
      <h4>Top countries by sample size (max 25)</h4>
      <div style="height:${Math.max(220, top.length * 18)}px"><canvas id="${canvasId}"></canvas></div>
    </div>
    <div class="gc-drill-section">
      <h4>All countries in this bucket</h4>
      <div class="gc-drill-facts">${rowHtml}</div>
    </div>`;

  _drillMiniChart(canvasId, "bar", {
    labels: top.map(x => x.country),
    datasets: [{ label: "Adoption %", data: top.map(x => x.rate),
      backgroundColor: top.map(x => x.rate >= avgRate ? "#43A047cc" : "#E5393599"),
      borderWidth: 0, borderRadius: 2 }],
  }, { responsive: true, maintainAspectRatio: false, indexAxis: "y",
    plugins: { legend: { display: false },
      tooltip: { callbacks: { label: c => {
        const x = top[c.dataIndex];
        return `${x.country}: ${x.rate.toFixed(1)}% · n=${x.n.toLocaleString()} (${x.adopted.toLocaleString()} agentic)`;
      } } } },
    scales: {
      x: { max: 100, ticks: { color: th.text, callback: v => v + "%" }, grid: { color: th.grid } },
      y: { ticks: { color: th.text, font: { size: 10 }, autoSkip: false }, grid: { display: false } },
    } });
}

function renderPricingToolsBody(host, rows, ctx) {
  const list = (rows || []).slice();
  const pricing = (ctx && ctx.pricing) || "paid";
  const accent = pricing === "paid" ? "#E53935" : "#43A047";
  if (!list.length) {
    host.innerHTML = `<div class="gc-drill-empty">No ${pricing} tools recorded in this bucket.</div>`;
    return;
  }
  const th = getTheme();
  const totalRepoHits = list.reduce((s, x) => s + x.repos, 0);
  const top = list.slice(0, 20);
  const canvasId = "gc-drill-tools-bar";

  const chips = list.map(x =>
    `<span class="gc-drill-chip">${_escHtml(x.agent)} · ${x.repos.toLocaleString()}</span>`
  ).join("");

  host.innerHTML = `
    <div class="gc-drill-section">
      <div class="gc-drill-timeline">
        <div class="gc-drill-stat"><span class="gc-drill-stat-lbl">Distinct tools</span><span class="gc-drill-stat-val">${list.length.toLocaleString()}</span></div>
        <div class="gc-drill-stat"><span class="gc-drill-stat-lbl">Repo-tool pairs</span><span class="gc-drill-stat-val">${totalRepoHits.toLocaleString()}</span></div>
        <div class="gc-drill-stat"><span class="gc-drill-stat-lbl">Leader</span><span class="gc-drill-stat-val">${_escHtml(list[0].agent)}</span></div>
      </div>
    </div>
    <div class="gc-drill-section">
      <h4>Top ${top.length} ${pricing} tools by repo count</h4>
      <div style="height:${Math.max(220, top.length * 22)}px"><canvas id="${canvasId}"></canvas></div>
    </div>
    <div class="gc-drill-section">
      <h4>All ${pricing} tools detected</h4>
      <div class="gc-drill-chips">${chips}</div>
    </div>`;

  _drillMiniChart(canvasId, "bar", {
    labels: top.map(x => x.agent),
    datasets: [{ label: "Repos", data: top.map(x => x.repos),
      backgroundColor: accent + "cc", borderWidth: 0, borderRadius: 2 }],
  }, { responsive: true, maintainAspectRatio: false, indexAxis: "y",
    plugins: { legend: { display: false },
      tooltip: { callbacks: { label: c => {
        const x = top[c.dataIndex];
        return `${x.agent}: ${x.repos.toLocaleString()} repos · ${x.pct.toFixed(1)}% of agentic bucket`;
      } } } },
    scales: {
      x: { ticks: { color: th.text }, grid: { color: th.grid } },
      y: { ticks: { color: th.text, font: { size: 10 }, autoSkip: false }, grid: { display: false } },
    } });
}

function closeDrillDrawer() {
  const drawer = document.getElementById("gc-drill-drawer");
  const backdrop = document.getElementById("gc-drill-backdrop");
  if (!drawer) return;
  drawer.setAttribute("aria-hidden", "true");
  drawer.hidden = true;
  if (backdrop) backdrop.hidden = true;
}

function _drillDownloadCSV() {
  if (!_drillLastRows.length) return;
  const cols = Array.from(new Set(_drillLastRows.flatMap(r => Object.keys(r))))
    .filter(k => !k.startsWith("_"));
  const data = _drillLastRows.map(r => cols.map(c => r[c] == null ? "" : r[c]));
  const csv = (typeof Papa !== "undefined" && Papa.unparse)
    ? Papa.unparse({ fields: cols, data })
    : [cols.join(","), ...data.map(row => row.map(v => `"${String(v).replace(/"/g, '""')}"`).join(","))].join("\n");
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `drill_${new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-")}.csv`;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

(function wireDrill() {
  document.addEventListener("DOMContentLoaded", () => {
    document.getElementById("gc-drill-close")?.addEventListener("click", closeDrillDrawer);
    document.getElementById("gc-drill-backdrop")?.addEventListener("click", closeDrillDrawer);
    document.getElementById("gc-drill-download")?.addEventListener("click", _drillDownloadCSV);
    document.addEventListener("keydown", e => {
      if (e.key === "Escape") {
        const drawer = document.getElementById("gc-drill-drawer");
        if (drawer && !drawer.hidden) closeDrillDrawer();
      }
    });
  });
})();

// Shared Chart.js onClick: looks up dataset._drillRows[index] and opens drawer.
function _drillOnChartClick(event, elements, chart) {
  if (!elements || !elements.length) return;
  const el = elements[0];
  const ds = chart.data.datasets[el.datasetIndex];
  if (!ds || !ds._drillRows) return;
  const rows = ds._drillRows[el.index];
  if (!rows) return;
  const title = (typeof ds._drillTitle === "function")
    ? ds._drillTitle(el.index, chart)
    : (ds._drillTitle || ds.label || "Repos");
  const subtitle = (typeof ds._drillSubtitle === "function")
    ? ds._drillSubtitle(el.index, chart)
    : (ds._drillSubtitle || "");
  const body = ds._drillBody;
  openDrillDrawer({ title, subtitle, rows, body });
}

// ══════════════════════════════════════════════════════════════════════════════
// GLOBAL LOADER (spinner overlay)
// ══════════════════════════════════════════════════════════════════════════════
(function injectLoaderStyles() {
  if (document.getElementById("gc-loader-style")) return;
  const s = document.createElement("style");
  s.id = "gc-loader-style";
  s.textContent = `
    .gc-loader{
      position:fixed;inset:0;display:flex;align-items:center;justify-content:center;
      background:var(--gc-bg, #f7f4ec);
      z-index:2000;opacity:0;pointer-events:none;transition:opacity .15s ease;
    }
    .gc-loader.is-visible{opacity:1;pointer-events:auto;transition:none}
    .gc-loader-card{
      position:relative;overflow:hidden;
      background:var(--gc-surface, #fffdf8);
      border:1px solid var(--gc-border-strong, #c4ba9f);
      border-radius:var(--gc-radius, 6px);
      padding:1rem 1.4rem 1.1rem 1.55rem;
      display:flex;align-items:center;gap:.95rem;
      box-shadow:var(--gc-shadow-modal, 0 8px 28px rgba(20,24,28,.16));
      min-width:240px;max-width:380px;
      font-family:"Segoe UI", system-ui, -apple-system, Roboto, sans-serif;
    }
    .gc-loader-card::before{
      content:"";position:absolute;left:0;top:0;bottom:0;width:3px;
      background:var(--gc-accent, #1d3557);
    }
    .gc-loader-body{display:flex;flex-direction:column;gap:.15rem;min-width:0}
    .gc-loader-brand{
      font-family:var(--gc-mono, "Cascadia Code", "JetBrains Mono", ui-monospace, SFMono-Regular, Consolas, monospace);
      font-size:.62rem;font-weight:700;text-transform:uppercase;letter-spacing:.14em;
      color:var(--gc-muted, #6d6554);line-height:1.2;
    }
    .gc-loader-brand b{color:var(--gc-accent, #1d3557);font-weight:800;letter-spacing:.08em;margin-right:.35rem}
    .gc-loader-label{
      font-size:.92rem;line-height:1.3;color:var(--gc-heading, #15130d);font-weight:600;
      white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:260px;
      display:flex;align-items:baseline;gap:0;
    }
    .gc-loader-text{display:inline-block}
    .gc-loader-dots{display:inline-block;width:1.2em;letter-spacing:.08em;text-align:left}
    .gc-loader-dots span{opacity:0;animation:gc-dot 1.2s infinite}
    .gc-loader-dots span:nth-child(1){animation-delay:0s}
    .gc-loader-dots span:nth-child(2){animation-delay:.3s}
    .gc-loader-dots span:nth-child(3){animation-delay:.6s}
    @keyframes gc-dot{0%,100%{opacity:0}20%,80%{opacity:1}}
    .gc-spinner{
      flex:0 0 auto;width:30px;height:30px;border-radius:50%;
      border:2.5px solid color-mix(in srgb, var(--gc-accent, #1d3557) 18%, transparent);
      border-top-color:var(--gc-accent, #1d3557);
      animation:gc-spin .8s linear infinite;
    }
    @keyframes gc-spin{to{transform:rotate(360deg)}}
    /* Inline spinner (for buttons or small zones) */
    .gc-spinner-sm{
      display:inline-block;width:12px;height:12px;border-radius:50%;
      border:2px solid color-mix(in srgb, var(--gc-accent, #1d3557) 22%, transparent);
      border-top-color:var(--gc-accent, #1d3557);
      animation:gc-spin .8s linear infinite;vertical-align:-2px;margin-right:.35rem;
    }
    @media (prefers-reduced-motion:reduce){.gc-spinner,.gc-spinner-sm{animation-duration:1.8s}}
  `;
  document.head.appendChild(s);
})();

const _loaderState = { count: 0, el: null, labelEl: null, shownAt: 0, hideTimer: null, showTimer: null, visible: false };
const _LOADER_MIN_VISIBLE_MS = 160;
const _LOADER_SHOW_DELAY_MS = 140;  // Only show if the op is still running after this.

function _ensureLoaderEl() {
  if (_loaderState.el) return _loaderState.el;
  const el = document.createElement("div");
  el.className = "gc-loader";
  el.setAttribute("role", "status");
  el.setAttribute("aria-live", "polite");
  const card = document.createElement("div");
  card.className = "gc-loader-card";
  const sp = document.createElement("div");
  sp.className = "gc-spinner";
  sp.setAttribute("aria-hidden", "true");
  const body = document.createElement("div");
  body.className = "gc-loader-body";
  const brand = document.createElement("div");
  brand.className = "gc-loader-brand";
  brand.innerHTML = "<b>gitcorpus.</b> working";
  const lblWrap = document.createElement("div");
  lblWrap.className = "gc-loader-label";
  const lbl = document.createElement("span");
  lbl.className = "gc-loader-text";
  lbl.textContent = "Rendering";
  const dots = document.createElement("span");
  dots.className = "gc-loader-dots";
  dots.innerHTML = "<span>.</span><span>.</span><span>.</span>";
  lblWrap.appendChild(lbl);
  lblWrap.appendChild(dots);
  body.appendChild(brand);
  body.appendChild(lblWrap);
  card.appendChild(sp);
  card.appendChild(body);
  el.appendChild(card);
  document.body.appendChild(el);
  _loaderState.el = el;
  _loaderState.labelEl = lbl;
  return el;
}

function _setLoaderLabel(text) {
  if (!_loaderState.labelEl) return;
  const t = String(text == null ? "" : text).replace(/[…\.]+\s*$/, "");
  _loaderState.labelEl.textContent = t || "Rendering";
}

function showLoader(label, opts) {
  const immediate = !!(opts && opts.immediate);
  const el = _ensureLoaderEl();
  if (_loaderState.hideTimer) { clearTimeout(_loaderState.hideTimer); _loaderState.hideTimer = null; }
  _loaderState.count += 1;
  if (label) _setLoaderLabel(label);
  if (_loaderState.visible) return;
  if (immediate) {
    if (_loaderState.showTimer) { clearTimeout(_loaderState.showTimer); _loaderState.showTimer = null; }
    el.classList.add("is-visible");
    _loaderState.visible = true;
    _loaderState.shownAt = Date.now();
    return;
  }
  if (_loaderState.showTimer) return;
  _loaderState.showTimer = setTimeout(() => {
    _loaderState.showTimer = null;
    if (_loaderState.count === 0) return;
    el.classList.add("is-visible");
    _loaderState.visible = true;
    _loaderState.shownAt = Date.now();
  }, _LOADER_SHOW_DELAY_MS);
}

function hideLoader() {
  if (_loaderState.count <= 0) return;
  _loaderState.count -= 1;
  if (_loaderState.count > 0) return;
  // Op finished before spinner was due — cancel it, never shown.
  if (_loaderState.showTimer) {
    clearTimeout(_loaderState.showTimer);
    _loaderState.showTimer = null;
    return;
  }
  if (!_loaderState.visible) return;
  const elapsed = Date.now() - _loaderState.shownAt;
  const wait = Math.max(0, _LOADER_MIN_VISIBLE_MS - elapsed);
  _loaderState.hideTimer = setTimeout(() => {
    _loaderState.hideTimer = null;
    if (_loaderState.count === 0 && _loaderState.el) {
      _loaderState.el.classList.remove("is-visible");
      _loaderState.visible = false;
    }
  }, wait);
}

// Wrap a render call so the loader stays visible until the browser has
// actually painted the new frame (prevents the hang-feeling on tab switch).
function withLoader(label, fn) {
  showLoader(label);
  requestAnimationFrame(() => {
    setTimeout(() => {
      try { fn(); } finally {
        requestAnimationFrame(() => setTimeout(hideLoader, 0));
      }
    }, 0);
  });
}

async function withLoaderAsync(label, asyncFn) {
  showLoader(label);
  try { return await asyncFn(); }
  finally { hideLoader(); }
}

// ══════════════════════════════════════════════════════════════════════════════
// EXPORT
// ══════════════════════════════════════════════════════════════════════════════
const EXPORT_TAB_ORDER = ["overview", "agents", "geography", "time", "size", "depth"];
const EXPORT_MAX_IMG_WIDTH = 1100;   // Tighter cap for the slim consulting layout.
const EXPORT_IMG_QUALITY = 0.9;      // JPEG quality — visually indistinguishable from PNG for charts.

// Curated 3-page consulting-style report: 12 charts total, 4 per page.
// Each chart carries a plain-English takeaway written for an exec reader.
const EXPORT_PAGES = [
  {
    eyebrow: "Chapter 01",
    title: "The adoption landscape",
    lede: "Where AI coding agents stand across the ecosystems compared — in aggregate, by depth of use, and over time.",
    charts: [
      { id: "chart-adoption-bars",     title: "Headline adoption rate, by stack",
        takeaway: "Share of repositories with detectable AI-agent activity. Bars show the 95% confidence margin." },
      { id: "chart-adoption-depth",    title: "Depth of use — not all adopters are equal",
        takeaway: "Breakdown of adopters across depth tiers, from latent one-off use to pervasive, routine committing." },
      { id: "chart-time-series",       title: "Adoption trajectory over time",
        takeaway: "Monthly share of repositories with active AI-agent commits. Highlights inflection points per stack." },
      { id: "chart-adoption-momentum", title: "Short-run momentum",
        takeaway: "Rolling-window adoption relative to the trailing baseline — who is accelerating right now." },
    ],
  },
  {
    eyebrow: "Chapter 02",
    title: "The tools powering adoption",
    lede: "Which specific agents the ecosystems are converging on — and whether the market is consolidating or fragmenting.",
    charts: [
      { id: "chart-adoption-per-agent", title: "Share of adopters per agent",
        takeaway: "Individual tool footprint inside each stack — reveals the de-facto standards for every language." },
      { id: "chart-agent-market-share", title: "Agent market share over time",
        takeaway: "Relative share of each tool month-by-month. Surfaces displacement, late entrants, and plateaus." },
      { id: "chart-agent-diversity",    title: "Agent diversity per repository",
        takeaway: "Projects running 1, 2, or 3+ tools in parallel. A dense mix signals hedging across vendors." },
      { id: "chart-paid-vs-free",       title: "Commercial vs. open-source agents",
        takeaway: "Share of adopters relying on paid commercial tools versus free or open-source alternatives." },
    ],
  },
  {
    eyebrow: "Chapter 03",
    title: "Reach, geography & project profile",
    lede: "Which regions, income levels, and project scales are driving uptake — and whether adoption is retrofit or greenfield.",
    charts: [
      { id: "chart-world-regions",       title: "Adoption by world region",
        takeaway: "Regional share of adopters, controlled for overall repository volume per stack." },
      { id: "chart-income-group",        title: "Adoption by country income group",
        takeaway: "Adoption rate across World Bank income tiers — probes the global reach of AI coding tools." },
      { id: "chart-size-stars",          title: "Project scale — star tiers",
        takeaway: "Adoption rate across small, mid-sized, and flagship projects (grouped by GitHub stars)." },
      { id: "chart-retrofit-greenfield", title: "Retrofit vs. greenfield adoption",
        takeaway: "Projects started before the AI-agent era (retrofit) versus after (greenfield). Reveals mid-flight willingness to adopt." },
    ],
  },
];

const EXPORT_HIGHLIGHT_IDS = new Set(EXPORT_PAGES.flatMap(p => p.charts.map(c => c.id)));

// Compress a chart canvas: downscale if wider than cap, flatten to white, emit JPEG.
// Typical reduction vs PNG base64: 5–10× smaller, which is the difference between
// a 50MB HTML blob (crashes on document.write) and a 5MB blob (fine).
function compressCanvasForExport(canvas) {
  if (!canvas || !canvas.width || !canvas.height) return null;
  const srcW = canvas.width, srcH = canvas.height;
  const scale = srcW > EXPORT_MAX_IMG_WIDTH ? (EXPORT_MAX_IMG_WIDTH / srcW) : 1;
  const outW = Math.round(srcW * scale);
  const outH = Math.round(srcH * scale);
  try {
    const tmp = document.createElement("canvas");
    tmp.width = outW; tmp.height = outH;
    const ctx = tmp.getContext("2d");
    ctx.fillStyle = "#ffffff";  // JPEG has no alpha — flatten transparent chart bg to white.
    ctx.fillRect(0, 0, outW, outH);
    ctx.drawImage(canvas, 0, 0, outW, outH);
    return tmp.toDataURL("image/jpeg", EXPORT_IMG_QUALITY);
  } catch (_) {
    try { return canvas.toDataURL("image/jpeg", EXPORT_IMG_QUALITY); }
    catch (_) { return null; }
  }
}

async function captureAllVisuals() {
  const savedTab = activeTab;
  const panels = [...document.querySelectorAll(".compare-tab-panel")];
  const wasHidden = panels.map(p => p.hidden);
  const activeBtns = [...document.querySelectorAll(".compare-tab")];
  const wasActive = activeBtns.map(b => b.classList.contains("active"));

  const images = {};
  const needed = new Set(EXPORT_HIGHLIGHT_IDS);
  const touchedInFastMode = [];  // Tabs we partial-rendered → must be invalidated after.

  try {
    for (let ti = 0; ti < EXPORT_TAB_ORDER.length && needed.size > 0; ti++) {
      const tab = EXPORT_TAB_ORDER[ti];
      const panel = document.getElementById("tab-" + tab);
      if (!panel) continue;

      const hasNeeded = [...panel.querySelectorAll("canvas[id]")].some(c => needed.has(c.id));
      if (!hasNeeded && _tabRenderedVersion[tab] !== _dataVersion) continue;

      panels.forEach(p => { p.hidden = (p.id !== "tab-" + tab); });
      activeTab = tab;

      const alreadyRendered = _tabRenderedVersion[tab] === _dataVersion;
      if (!alreadyRendered) {
        // Fast mode: mkChart skips all non-highlight charts + yields become no-ops.
        _exportFastMode = true;
        try { await renderActiveTab(); } catch (_) {}
        _exportFastMode = false;
        touchedInFastMode.push(tab);
        await new Promise(r => requestAnimationFrame(() => r()));
      } else {
        await new Promise(r => requestAnimationFrame(() => r()));
      }

      panel.querySelectorAll("canvas[id]").forEach(c => {
        if (!needed.has(c.id)) return;
        const url = compressCanvasForExport(c);
        if (url) { images[c.id] = url; needed.delete(c.id); }
      });
    }
  } finally {
    _exportFastMode = false;
  }

  // Tabs we only partially rendered must be invalidated so they re-render in full
  // the next time the user visits them.
  for (const tab of touchedInFastMode) _tabRenderedVersion[tab] = -1;

  panels.forEach((p, i) => { p.hidden = wasHidden[i]; });
  activeBtns.forEach((b, i) => {
    if (wasActive[i]) { b.classList.add("active"); b.setAttribute("aria-selected", "true"); }
    else { b.classList.remove("active"); b.setAttribute("aria-selected", "false"); }
  });
  activeTab = savedTab;
  if (_tabRenderedVersion[savedTab] !== _dataVersion) {
    try { await renderActiveTab(); } catch (_) {}
  }

  return { images, htmlBlocks: {} };
}

function escapeHtmlExport(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function summaryTableRowsHTML() {
  const all = getFilteredRows();
  const labels = [...new Set(all.map(r => r._stack || r.stack))];
  return labels.map(lbl => {
    const rows = all.filter(r => (r._stack || r.stack) === lbl);
    const n = rows.length; const ad = rows.filter(r => r._adopted).length;
    const ci = wilsonCI(ad, n);
    return `<tr><td class="stack-cell">${escapeHtmlExport(lbl)}</td><td>${n.toLocaleString()}</td><td>${ad.toLocaleString()}</td><td class="num"><strong>${pct(ci.mid)}</strong></td><td class="num muted">${pct(ci.lo)} – ${pct(ci.hi)}</td></tr>`;
  }).join("");
}

function kpiCardsForExport() {
  const nodes = document.querySelectorAll("#compare-kpi-grid .compare-kpi");
  const items = [];
  nodes.forEach(k => {
    const label = (k.querySelector(".compare-kpi-label")?.textContent || "").trim();
    const value = (k.querySelector(".compare-kpi-value")?.textContent || "").trim();
    const sub = (k.querySelector(".compare-kpi-sub")?.textContent || "").trim();
    if (label || value) items.push({ label, value, sub });
  });
  return items;
}

function datasetsTableHTML() {
  if (typeof stacks === "undefined" || !stacks.length) return "";
  const rows = stacks.map(s => {
    const n = Array.isArray(s.rows) ? s.rows.length : 0;
    const file = s.filename || "—";
    return `<tr>
      <td class="stack-cell">${escapeHtmlExport(s.label)}</td>
      <td class="file-cell">${escapeHtmlExport(file)}</td>
      <td class="num">${n.toLocaleString()}</td>
    </tr>`;
  }).join("");
  return `
    <section class="summary-section avoid-break">
      <h2>Datasets analysed</h2>
      <p class="section-intro">Source CSVs loaded for this comparison, with repository counts before adoption filters.</p>
      <table class="summary-table">
        <thead><tr><th>Stack</th><th>Source file</th><th>Repos</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </section>`;
}

function adoptionDepthTableHTML() {
  const all = getFilteredRows();
  const labels = [...new Set(all.map(r => r._stack || r.stack))];
  const depths = ADOPTION_DEPTH_ORDER;  // none, latent, limited, consistent, pervasive
  const headerCells = depths.map(d => `<th class="num">${escapeHtmlExport(d.charAt(0).toUpperCase() + d.slice(1))}</th>`).join("");
  const body = labels.map(lbl => {
    const rows = all.filter(r => (r._stack || r.stack) === lbl);
    const n = rows.length || 1;
    const cells = depths.map(d => {
      const k = rows.filter(r => (r._level || "").toLowerCase() === d).length;
      const pctv = (k / n * 100);
      return `<td class="num">${k.toLocaleString()}<span class="muted-inline"> (${pctv.toFixed(1)}%)</span></td>`;
    }).join("");
    return `<tr><td class="stack-cell">${escapeHtmlExport(lbl)}</td>${cells}</tr>`;
  }).join("");
  return `
    <section class="summary-section avoid-break">
      <h2>Adoption depth breakdown</h2>
      <p class="section-intro">Share of repositories at each depth tier. <em>None</em> = no AI signal; <em>latent/limited</em> = sporadic use; <em>consistent/pervasive</em> = the agent is a routine committer.</p>
      <table class="summary-table">
        <thead><tr><th>Stack</th>${headerCells}</tr></thead>
        <tbody>${body}</tbody>
      </table>
    </section>`;
}

function topAgentsTableHTML() {
  const all = getFilteredRows();
  const labels = [...new Set(all.map(r => r._stack || r.stack))];
  const perStack = labels.map(lbl => {
    const rows = all.filter(r => (r._stack || r.stack) === lbl && r._adopted);
    const counts = {};
    rows.forEach(r => (r._agents || []).forEach(a => { counts[a] = (counts[a] || 0) + 1; }));
    const top = Object.entries(counts).sort((a, b) => b[1] - a[1]).slice(0, 5);
    const total = rows.length || 1;
    return { lbl, top, total };
  });
  const body = perStack.map(({ lbl, top, total }) => {
    const items = top.length
      ? top.map(([a, k]) => `<span class="agent-chip">${escapeHtmlExport(a)} <span class="agent-chip-n">${k.toLocaleString()} · ${(k / total * 100).toFixed(1)}%</span></span>`).join(" ")
      : `<span class="muted-inline">no adopted repos</span>`;
    return `<tr><td class="stack-cell">${escapeHtmlExport(lbl)}</td><td>${items}</td></tr>`;
  }).join("");
  return `
    <section class="summary-section avoid-break">
      <h2>Top agents per stack</h2>
      <p class="section-intro">The five most-detected AI coding agents in each stack, counted across adopted repositories only.</p>
      <table class="summary-table">
        <thead><tr><th>Stack</th><th>Top 5 agents (repos · share of adopters)</th></tr></thead>
        <tbody>${body}</tbody>
      </table>
    </section>`;
}

function countryReachTableHTML() {
  const all = getFilteredRows();
  const labels = [...new Set(all.map(r => r._stack || r.stack))];
  const body = labels.map(lbl => {
    const rows = all.filter(r => (r._stack || r.stack) === lbl);
    const cset = new Set(rows.map(r => r._country).filter(Boolean));
    const adopters = rows.filter(r => r._adopted);
    const adopterCountries = new Set(adopters.map(r => r._country).filter(Boolean));
    const counts = {};
    adopters.forEach(r => { if (r._country) counts[r._country] = (counts[r._country] || 0) + 1; });
    const top = Object.entries(counts).sort((a, b) => b[1] - a[1]).slice(0, 5);
    const topStr = top.length
      ? top.map(([c, k]) => `${escapeHtmlExport(c)} (${k.toLocaleString()})`).join(", ")
      : "—";
    return `<tr>
      <td class="stack-cell">${escapeHtmlExport(lbl)}</td>
      <td class="num">${cset.size.toLocaleString()}</td>
      <td class="num">${adopterCountries.size.toLocaleString()}</td>
      <td>${topStr}</td>
    </tr>`;
  }).join("");
  return `
    <section class="summary-section avoid-break">
      <h2>Country reach</h2>
      <p class="section-intro">Where each stack's repositories are hosted, by owner location, and which countries contribute adopters.</p>
      <table class="summary-table">
        <thead><tr><th>Stack</th><th>Countries</th><th>Adopter countries</th><th>Top 5 adopter countries (repos)</th></tr></thead>
        <tbody>${body}</tbody>
      </table>
    </section>`;
}

const EXPORT_TAB_LABELS = {
  overview:  "Overview",
  agents:    "Agents",
  geography: "Geography",
  time:      "Time Series",
  size:      "Size",
  depth:     "Depth & Ecosystems",
};
const EXPORT_CATEGORY_ORDER = ["Overview", "Agents", "Geography", "Time Series", "Size", "Depth & Ecosystems", "Other"];

function categorizeChartsForExport(images, htmlBlocks) {
  const tabNames = {
    "tab-overview":  "Overview",
    "tab-agents":    "Agents",
    "tab-geography": "Geography",
    "tab-time":      "Time Series",
    "tab-size":      "Size",
    "tab-depth":     "Depth & Ecosystems",
  };
  const grouped = {};
  EXPORT_CATEGORY_ORDER.forEach(c => { grouped[c] = []; });

  Object.keys(images || {}).forEach(id => {
    const canvas = document.getElementById(id);
    if (!canvas) return;
    const panel = canvas.closest(".compare-tab-panel");
    const cat = tabNames[panel && panel.id] || "Other";
    const card = canvas.closest(".compare-chart-card");
    const wrap = canvas.closest(".compare-chart-wrap");
    let heading = null;
    if (wrap) {
      let prev = wrap.previousElementSibling;
      while (prev && !/^H[1-6]$/.test(prev.tagName)) prev = prev.previousElementSibling;
      if (prev && card && card.contains(prev)) heading = prev;
    }
    if (!heading && card) heading = card.querySelector("h3, h4");
    const title = (heading ? heading.textContent : id).trim().replace(/\s+/g, " ");
    const info = (typeof infoEntryFor === "function" ? infoEntryFor(id) : null) || {};
    grouped[cat].push({ kind: "img", id, title, info, img: images[id] });
  });

  Object.entries(htmlBlocks || {}).forEach(([id, blk]) => {
    const cat = EXPORT_TAB_LABELS[blk.tab] || "Other";
    // Try to lookup info by the container id (slot ids like "compare-country-heatmap-a" won't match;
    // fall back to the parent container id).
    let info = (typeof infoEntryFor === "function" ? infoEntryFor(id) : null) || null;
    if (!info) {
      const base = id.replace(/-[ab]$/, "");
      info = (typeof infoEntryFor === "function" ? infoEntryFor(base) : null) || {};
    }
    grouped[cat].push({ kind: "html", id, title: blk.title || id, info, html: blk.html });
  });

  return EXPORT_CATEGORY_ORDER.filter(c => grouped[c].length).map(c => ({ category: c, items: grouped[c] }));
}

function buildExportHTML(images, htmlBlocks, forPrint, autoPrint) {
  const now = new Date();
  const date = now.toLocaleDateString("en-US", { year: "numeric", month: "long", day: "numeric" });
  const stacksLabels = (typeof stacks !== "undefined" && stacks.length) ? stacks.map(s => s.label) : [];
  const stacksList = stacksLabels.join(" · ");
  const allRows = getFilteredRows();
  const totalRepos = allRows.length;
  const adoptedRepos = allRows.filter(r => r._adopted).length;
  const adoptPct = totalRepos ? ((adoptedRepos / totalRepos) * 100).toFixed(1) : "—";

  const totalPages = EXPORT_PAGES.length;

  const renderChartCell = (chart) => {
    const img = images && images[chart.id];
    const inner = img
      ? `<div class="ex-chart-img"><img src="${img}" alt="${escapeHtmlExport(chart.title)}"></div>`
      : `<div class="ex-chart-img ex-chart-missing">Chart unavailable</div>`;
    return `
      <article class="ex-chart">
        <h3 class="ex-chart-title">${escapeHtmlExport(chart.title)}</h3>
        ${inner}
        <p class="ex-chart-takeaway">${escapeHtmlExport(chart.takeaway)}</p>
      </article>`;
  };

  const pagesHTML = EXPORT_PAGES.map((pg, idx) => `
    <section class="ex-page">
      <header class="ex-header">
        <div class="ex-header-brand"><span class="ex-brand-mark">gitcorpus.</span><span class="ex-brand-divider">|</span><span class="ex-brand-report">Cross-Stack AI Adoption Report</span></div>
        <div class="ex-header-meta">${escapeHtmlExport(date)}</div>
      </header>
      <div class="ex-intro">
        <div class="ex-eyebrow">${escapeHtmlExport(pg.eyebrow)}</div>
        <h2 class="ex-title">${escapeHtmlExport(pg.title)}</h2>
        <p class="ex-lede">${escapeHtmlExport(pg.lede)}</p>
        ${idx === 0 ? `
          <div class="ex-context">
            <div class="ex-context-item"><span class="ex-context-label">Stacks</span><span class="ex-context-value">${escapeHtmlExport(stacksList || "—")}</span></div>
            <div class="ex-context-item"><span class="ex-context-label">Repositories</span><span class="ex-context-value">${totalRepos.toLocaleString()}</span></div>
            <div class="ex-context-item"><span class="ex-context-label">Adopters</span><span class="ex-context-value">${adoptedRepos.toLocaleString()} <span class="ex-context-sub">(${adoptPct}%)</span></span></div>
          </div>` : ""}
      </div>
      <div class="ex-grid">
        ${pg.charts.map(renderChartCell).join("")}
      </div>
      <footer class="ex-footer">
        <span class="ex-footer-left">gitcorpus. — Confidential strategy brief</span>
        <span class="ex-footer-right">Page ${idx + 1} of ${totalPages}</span>
      </footer>
    </section>
  `).join("");

  const css = `
    *{box-sizing:border-box}
    :root{
      --brand:#102a43;--brand-soft:#1d3557;--accent:#a8814f;
      --text:#1a1a1a;--muted:#5f5a52;--border:#d9d2c0;--border-soft:#ebe7d9;
      --surface:#ffffff;--surface-alt:#fbf8f0;
    }
    html,body{margin:0;padding:0;background:#f2eee2}
    body{
      font-family:Georgia,"Times New Roman",Times,"Source Serif Pro",serif;
      color:var(--text);font-size:11pt;line-height:1.5;
      -webkit-font-smoothing:antialiased;
    }
    .ex-doc{display:flex;flex-direction:column;gap:14mm;padding:12mm 0}
    .ex-page{
      background:var(--surface);
      width:210mm;min-height:297mm;
      margin:0 auto;padding:14mm 16mm 12mm 16mm;
      display:flex;flex-direction:column;
      box-shadow:0 2px 12px rgba(0,0,0,.08);
      position:relative;
    }
    /* Header */
    .ex-header{
      display:flex;justify-content:space-between;align-items:baseline;
      padding-bottom:3mm;border-bottom:1.5pt solid var(--brand);
      margin-bottom:6mm;
    }
    .ex-header-brand{display:flex;align-items:baseline;gap:3mm;color:var(--brand)}
    .ex-brand-mark{
      font-family:Georgia,serif;font-weight:700;font-size:13pt;
      letter-spacing:-.01em;color:var(--brand);
    }
    .ex-brand-divider{color:var(--border);font-weight:400}
    .ex-brand-report{
      font-family:-apple-system,"Helvetica Neue",Arial,sans-serif;
      font-size:9pt;text-transform:uppercase;letter-spacing:.15em;
      color:var(--muted);font-weight:600;
    }
    .ex-header-meta{
      font-family:-apple-system,"Helvetica Neue",Arial,sans-serif;
      font-size:8.5pt;color:var(--muted);text-transform:uppercase;letter-spacing:.1em;
    }
    /* Chapter intro */
    .ex-intro{margin-bottom:5mm}
    .ex-eyebrow{
      font-family:-apple-system,"Helvetica Neue",Arial,sans-serif;
      font-size:8pt;font-weight:700;letter-spacing:.2em;text-transform:uppercase;
      color:var(--accent);margin-bottom:2mm;
    }
    .ex-title{
      font-family:Georgia,serif;font-weight:700;font-size:22pt;
      color:var(--brand);margin:0 0 3mm;line-height:1.15;letter-spacing:-.01em;
    }
    .ex-lede{
      font-size:10.5pt;color:var(--text);margin:0;max-width:170mm;
      line-height:1.5;font-style:italic;
    }
    /* Context strip on page 1 */
    .ex-context{
      display:flex;gap:0;margin-top:4mm;
      border-top:.5pt solid var(--border);border-bottom:.5pt solid var(--border);
      padding:3mm 0;
    }
    .ex-context-item{
      flex:1;display:flex;flex-direction:column;gap:1mm;
      padding:0 4mm;border-right:.5pt solid var(--border-soft);
    }
    .ex-context-item:first-child{padding-left:0}
    .ex-context-item:last-child{border-right:none;padding-right:0}
    .ex-context-label{
      font-family:-apple-system,"Helvetica Neue",Arial,sans-serif;
      font-size:7.5pt;font-weight:700;letter-spacing:.15em;text-transform:uppercase;
      color:var(--muted);
    }
    .ex-context-value{
      font-family:Georgia,serif;font-size:11pt;color:var(--brand);font-weight:700;
    }
    .ex-context-sub{color:var(--muted);font-weight:400;font-size:9.5pt;margin-left:1mm}
    /* 2x2 chart grid */
    .ex-grid{
      display:grid;grid-template-columns:1fr 1fr;
      gap:5mm 6mm;flex:1;margin-top:3mm;
    }
    .ex-chart{
      display:flex;flex-direction:column;
      border:.5pt solid var(--border);background:var(--surface);
      padding:3mm 3.5mm 3mm;border-radius:1mm;
      break-inside:avoid;page-break-inside:avoid;
    }
    .ex-chart-title{
      font-family:Georgia,serif;font-weight:700;font-size:10.5pt;
      color:var(--brand);margin:0 0 2mm;line-height:1.25;
      padding-bottom:1.5mm;border-bottom:.5pt solid var(--border-soft);
    }
    .ex-chart-img{
      flex:1;display:flex;align-items:center;justify-content:center;
      background:#fff;overflow:hidden;min-height:48mm;max-height:70mm;
    }
    .ex-chart-img img{max-width:100%;max-height:70mm;width:auto;height:auto;display:block}
    .ex-chart-missing{
      color:var(--muted);font-style:italic;font-size:9pt;
      border:.5pt dashed var(--border);
    }
    .ex-chart-takeaway{
      font-size:8.5pt;color:var(--text);margin:2mm 0 0;line-height:1.4;
      padding-top:1.5mm;border-top:.5pt solid var(--border-soft);
    }
    /* Footer */
    .ex-footer{
      display:flex;justify-content:space-between;align-items:center;
      margin-top:5mm;padding-top:3mm;border-top:.5pt solid var(--border);
      font-family:-apple-system,"Helvetica Neue",Arial,sans-serif;
      font-size:7.5pt;color:var(--muted);letter-spacing:.1em;text-transform:uppercase;
    }
    .ex-footer-left{font-weight:600}
    .ex-footer-right{font-weight:400}
    /* Print */
    ${forPrint ? `
      @page{size:A4;margin:0}
      @media print{
        html,body{background:#fff}
        .ex-doc{gap:0;padding:0}
        .ex-page{
          width:auto;min-height:0;height:auto;
          margin:0;box-shadow:none;
          padding:12mm 14mm 10mm 14mm;
          page-break-after:always;break-after:page;
        }
        .ex-page:last-child{page-break-after:auto;break-after:auto}
        .ex-chart{box-shadow:none}
      }
    ` : ""}
  `;

  const autoPrintScript = autoPrint
    ? `<script>window.addEventListener("load",function(){setTimeout(function(){try{window.focus();window.print();}catch(e){}},600);});</script>`
    : "";

  return `<!DOCTYPE html><html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Cross-Stack AI Adoption Report — gitcorpus.</title>
<style>${css}</style>
</head><body>
<div class="ex-doc">
  ${pagesHTML}
</div>
${autoPrintScript}
</body></html>`;
}

function setExportBusy(isBusy) {
  document.querySelectorAll("#btn-export-html, #btn-export-pdf").forEach(btn => {
    if (!btn) return;
    btn.disabled = !!isBusy;
    if (isBusy) {
      if (!btn.dataset._origLabel) btn.dataset._origLabel = btn.textContent;
      btn.textContent = "Preparing…";
    } else if (btn.dataset._origLabel) {
      btn.textContent = btn.dataset._origLabel;
      delete btn.dataset._origLabel;
    }
  });
}

async function exportHTML() {
  setExportBusy(true);
  showLoader("Rendering", { immediate: true });
  // Let the loader actually paint before we start mutating tab visibility.
  await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
  try {
    const { images, htmlBlocks } = await captureAllVisuals();
    const blob = new Blob([buildExportHTML(images, htmlBlocks, false)], { type: "text/html;charset=utf-8" });
    const a = document.createElement("a"); a.href = URL.createObjectURL(blob);
    a.download = `gitcorpus_cross-stack_${new Date().toISOString().slice(0,10)}.html`; a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  } finally {
    hideLoader();
    setExportBusy(false);
  }
}

// Hidden iframe → print dialog. No pop-up window = no pop-up blocker,
// and no document.write of multi-MB strings that crash Chrome.
function _printViaIframe(html) {
  return new Promise(resolve => {
    const blob = new Blob([html], { type: "text/html;charset=utf-8" });
    const blobUrl = URL.createObjectURL(blob);
    const iframe = document.createElement("iframe");
    iframe.style.cssText = "position:fixed;right:0;bottom:0;width:0;height:0;border:0;opacity:0;pointer-events:none";
    iframe.setAttribute("aria-hidden", "true");
    let done = false;
    const cleanup = () => {
      if (done) return;
      done = true;
      try { URL.revokeObjectURL(blobUrl); } catch (_) {}
      setTimeout(() => { try { iframe.remove(); } catch (_) {} }, 60000);
      resolve();
    };
    iframe.addEventListener("load", () => {
      setTimeout(() => {
        try {
          iframe.contentWindow.focus();
          iframe.contentWindow.print();
        } catch (_) {}
        cleanup();
      }, 400);
    });
    iframe.src = blobUrl;
    document.body.appendChild(iframe);
  });
}

async function exportPDF() {
  setExportBusy(true);
  showLoader("Rendering", { immediate: true });
  // Let the loader paint a full frame before captureAllVisuals starts toggling panels.
  await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
  try {
    const { images, htmlBlocks } = await captureAllVisuals();
    const html = buildExportHTML(images, htmlBlocks, true, /* autoPrint */ false);
    await _printViaIframe(html);
  } finally {
    hideLoader();
    setExportBusy(false);
  }
}

// ══════════════════════════════════════════════════════════════════════════════
// EVENT WIRING
// ══════════════════════════════════════════════════════════════════════════════
document.querySelectorAll(".compare-tab").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".compare-tab").forEach(b => { b.classList.remove("active"); b.setAttribute("aria-selected","false"); });
    document.querySelectorAll(".compare-tab-panel").forEach(p => { p.hidden = true; });
    btn.classList.add("active"); btn.setAttribute("aria-selected","true");
    activeTab = btn.dataset.tab;
    const panel = document.getElementById("tab-" + activeTab);
    panel.hidden = false;
    panel.style.visibility = "";  // Ensure visible for cache-hit path too.

    // Cache hit: this tab was already rendered at the current data version and
    // nothing has changed since. Chart.js canvases retained their bitmaps
    // across the hidden toggle, so the charts are still on screen. Just show
    // the panel — no re-render, no computation, no latency.
    if (_tabRenderedVersion[activeTab] === _dataVersion) {
      return;
    }

    // Cache miss: hide content behind the loader while we render.
    panel.style.visibility = "hidden";
    showLoader(`Loading ${btn.textContent.trim()}…`, { immediate: true });
    requestAnimationFrame(() => {
      setTimeout(async () => {
        try { await renderActiveTab(); }
        finally {
          requestAnimationFrame(() => {
            panel.style.visibility = "";
            hideLoader();
          });
        }
      }, 0);
    });
  });
});

const dropzone = document.getElementById("compare-dropzone");
const fileInput = document.getElementById("compare-file-input");
if (dropzone) {
  dropzone.addEventListener("click",   e => { if (e.target.tagName !== "LABEL") fileInput.click(); });
  dropzone.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") fileInput.click(); });
  dropzone.addEventListener("dragover",  e => { e.preventDefault(); dropzone.classList.add("drag-over"); });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("drag-over"));
  dropzone.addEventListener("drop", e => { e.preventDefault(); dropzone.classList.remove("drag-over"); addFiles([...e.dataTransfer.files].filter(f => f.name.endsWith(".csv"))); });
}
if (fileInput) { fileInput.addEventListener("change", () => { addFiles([...fileInput.files]); fileInput.value = ""; }); }

document.getElementById("compare-stacks-tbody")?.addEventListener("click", e => {
  const rem = e.target.closest(".compare-remove"); if (rem) { removeStack(parseInt(rem.dataset.idx, 10)); return; }
  const dl  = e.target.closest(".compare-download"); if (dl)  { handleStackDownload(parseInt(dl.dataset.idx, 10)); return; }
});
document.getElementById("compare-stacks-tbody")?.addEventListener("change", e => {
  const inp = e.target.closest(".compare-label-input"); if (!inp) return;
  stacks[parseInt(inp.dataset.idx, 10)].label = inp.value.trim() || stacks[parseInt(inp.dataset.idx, 10)].filename;
  renderAll();
  persistStacks();
});
document.getElementById("compare-clear-all")?.addEventListener("click", clearAllStacks);

// ── Detection run picker ────────────────────────────────────────────────────
(function() {
  const select = document.getElementById("compare-run-select");
  const stackInput = document.getElementById("compare-run-stack");
  const loadBtn = document.getElementById("compare-run-load");
  const status = document.getElementById("compare-run-status");
  if (!select || !loadBtn) return;

  async function loadRuns() {
    try {
      const resp = await fetch("/compare/runs", { headers: { Accept: "application/json" } });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      const runs = Array.isArray(data.runs) ? data.runs : [];
      select.innerHTML = "";
      if (!runs.length) {
        const opt = document.createElement("option");
        opt.value = ""; opt.textContent = "No finished detections yet";
        select.appendChild(opt);
        loadBtn.disabled = true;
        return;
      }
      const placeholder = document.createElement("option");
      placeholder.value = ""; placeholder.textContent = "Select a finished detection…";
      select.appendChild(placeholder);
      for (const r of runs) {
        const opt = document.createElement("option");
        opt.value = String(r.id);
        const parts = [`#${r.number || r.id}`];
        if (r.repos_with_signal != null) parts.push(`${r.repos_with_signal} signalled`);
        if (r.agent_count != null) parts.push(`${r.agent_count} agents`);
        if (r.finished_at) parts.push(r.finished_at);
        opt.textContent = parts.join(" · ");
        select.appendChild(opt);
      }
      loadBtn.disabled = true;
    } catch (err) {
      select.innerHTML = `<option value="">Failed to load (${err.message || err})</option>`;
      loadBtn.disabled = true;
    }
  }

  function syncEnabled() {
    loadBtn.disabled = !(select.value && stackInput.value.trim());
  }
  select.addEventListener("change", syncEnabled);
  stackInput.addEventListener("input", syncEnabled);

  loadBtn.addEventListener("click", async () => {
    const runId = select.value;
    const stack = stackInput.value.trim();
    if (!runId || !stack) return;
    loadBtn.disabled = true;
    status.textContent = "Fetching dataset…";
    showLoader(`Fetching detection #${runId}…`);
    try {
      const url = `/runs/${encodeURIComponent(runId)}/export?format=comparison&stack=${encodeURIComponent(stack)}`;
      const resp = await fetch(url);
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const csvText = await resp.text();
      _setLoaderLabel("Parsing results");
      const rows = await new Promise((res) => {
        Papa.parse(csvText, { header: true, skipEmptyLines: true, complete: r => res(r.data) });
      });
      if (!rows || !rows.length) throw new Error("empty dataset");
      const filename = `run-${runId}-${stack.replace(/[^a-zA-Z0-9._-]+/g, "-")}.csv`;
      stacks.push({ filename, label: stack, rows, enriched: rows.map(enrichRow), source: "detection", runId });
      refreshStackTable();
      persistStacks();
      status.textContent = `Loaded ${rows.length} rows as "${stack}".`;
      stackInput.value = "";
      select.value = "";
    } catch (err) {
      status.textContent = `Failed: ${err.message || err}`;
    } finally {
      hideLoader();
      syncEnabled();
    }
  });

  loadRuns();
})();

(function bootstrapHydration() {
  let hadSaved = false;
  try { hadSaved = localStorage.getItem(_HAS_STACKS_KEY) === "1"; } catch (_) {}
  if (hadSaved) showLoader("Restoring your datasets…", { immediate: true });
  hydrateStacks()
    .then(ok => { if (ok) refreshStackTable(); })
    .finally(() => { if (hadSaved) hideLoader(); });
})();

// ── Sidebar collapse/pin ─────────────────────────────────────────────────────
(function() {
  const sidebar = document.getElementById("compare-sidebar");
  const edge = document.getElementById("compare-sidebar-edge");
  if (!sidebar || !edge) return;
  const PIN_KEY = "compare_sidebar_pinned";
  let closeTimer = null;
  const open  = () => { if (closeTimer) { clearTimeout(closeTimer); closeTimer = null; } sidebar.classList.add("is-open"); };
  const close = () => { closeTimer = setTimeout(() => sidebar.classList.remove("is-open"), 180); };
  edge.addEventListener("mouseenter", open);
  edge.addEventListener("mouseleave", close);
  sidebar.addEventListener("mouseenter", open);
  sidebar.addEventListener("mouseleave", close);
  edge.addEventListener("click", () => {
    const pinned = sidebar.classList.toggle("is-pinned");
    try { localStorage.setItem(PIN_KEY, pinned ? "1" : "0"); } catch (_) {}
    edge.setAttribute("aria-pressed", pinned ? "true" : "false");
  });
  try { if (localStorage.getItem(PIN_KEY) === "1") sidebar.classList.add("is-pinned"); } catch (_) {}
})();

document.getElementById("btn-export-html")?.addEventListener("click", exportHTML);
document.getElementById("btn-export-pdf")?.addEventListener("click",  exportPDF);
document.getElementById("theme-toggle")?.addEventListener("click",    () => { bumpDataVersion(); setTimeout(renderActiveTab, 80); });

})();
