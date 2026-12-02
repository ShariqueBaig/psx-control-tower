"""Shared helpers for the Control Tower Streamlit UI.

Rules followed everywhere in app/:
  * Untrusted text (circulars, documents, AI output, user reasons) is never rendered as HTML.
    Custom HTML (tags, panels, status bar) only ever contains html.escape()d values.
  * DB reads are never cached (state changes on every action); only bootstrap is cached.
  * Every action goes through run_action(): governance errors become st.error / st.warning,
    never a traceback; success -> flash message + st.rerun().

Visual system (see .streamlit/config.toml for the theme tokens):
  * Provenance marks tell the audience who produced every block on screen:
      RULES (solid ink)  ·  AI DRAFT (dashed outline)  ·  HUMAN (green)
  * Status tags are small mono labels with one colour per meaning:
      green = done / safe · amber = waiting on a human · red = blocked / alert · blue = information.
  * Motion is reserved for rare moments (a Tier-3 block, a quarantine). Buttons get a press scale.
"""
from __future__ import annotations

import base64
import functools
import html
import json
import re
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

from ctower import bootstrap  # noqa: E402
from ctower.core import approvals, audit, db, llm_gateway, policy, system, users  # noqa: E402

APP_TITLE = "Rule-to-Enforcement Control Tower"
DEFAULT_USER = "u_co"
USER_KEY = "acting_as"            # persistent (non-widget) key; tests set this directly
_USER_WIDGET = "_acting_as_select"
VIEW_MODE_KEY = "view_mode"       # "guided" (default for first-timers) | "full"
_VIEW_WIDGET = "_view_mode_select"
FLASH_KEY = "_flash"

CANARY_EVENTS = {"canary_planted", "canary_failed", "canary_passed"}

PAGES = {
    "home": "Home.py",
    "regulatory": "pages/1_Regulatory.py",
    "surveillance": "pages/2_Surveillance.py",
    "kyc": "pages/3_KYC.py",
    "approvals": "pages/4_Approvals.py",
    "audit": "pages/5_Audit_and_Evidence.py",
    "config": "pages/6_Config_and_Policy.py",
    "fit": "pages/7_How_it_fits_in.py",
    "benefits": "pages/8_What_each_institution_gets.py",
    "lab": "pages/9_Presenter_lab.py",
}

# Official logos (added by the user): shared with the deck, embedded as data URIs.
LOGO_DIR = ROOT / "presentation" / "assets"

# Chart palette (kept in sync with the CSS tokens below)
INK, INK_3, RULE = "#141412", "#66645C", "#CFCBC0"
RED, AMBER, GREEN, BLUE, AI_COLOR = "#D9402A", "#C98A12", "#0F4D3A", "#2B5C8A", "#4A4A6A"
MUTED_BAR = "#B9B4A7"


# --------------------------------------------------------------------------- bootstrap
@st.cache_resource(show_spinner=False)
def _boot(db_path: str) -> bool:
    """init_app() once per process per DB path (tests use a fresh temp DB each)."""
    bootstrap.init_app()
    return True


def init() -> None:
    _boot(str(db.get_db_path()))


def reset_demo() -> None:
    """Wipe the demo DB and re-seed v1 config. Clears caches and per-session UI state."""
    bootstrap.init_app(reset=True)
    st.cache_resource.clear()
    st.cache_data.clear()
    try:
        from ctower.core import data_access
        data_access.clear_cache()
    except Exception:  # noqa: BLE001 - cache clearing is best-effort
        pass
    keep = {USER_KEY, _USER_WIDGET, VIEW_MODE_KEY, _VIEW_WIDGET, "welcome_shown"}
    for k in list(st.session_state.keys()):
        if k not in keep:
            del st.session_state[k]
    init()


# --------------------------------------------------------------------------- styling
_CSS = """
<style>
:root{
  --ink:#1B1E24; --ink-2:#474B53; --ink-3:#7C786D; --paper:#F6F5F1; --paper-2:#ECEAE3; --card:#FCFBF8;
  --rule:#DCD8CC; --rule-2:#E7E4DB;
  --red:#A8321E; --red-bg:#F7E7E2; --amber:#A86412; --amber-bg:#F6EBDD; --green:#2D6A4F; --green-bg:#E5EFE8;
  --blue:#2B5C8A; --blue-bg:#E4ECF3; --ai:#5B5A8C; --ai-bg:#F0EFF5;
  --ease-out:cubic-bezier(0.23,1,0.32,1);
  --mono:"IBM Plex Mono","Cascadia Mono",Consolas,monospace;
  --serif:"Source Serif 4","Sitka Text",Georgia,serif;
  --sans:"IBM Plex Sans","Segoe UI",system-ui,sans-serif;
}

/* ---- chrome: no deploy button, no rainbow line, calm header ---- */
[data-testid="stDecoration"], [data-testid="stAppDeployButton"], [data-testid="stMainMenu"]{display:none !important}
header[data-testid="stHeader"]{background:transparent}
.block-container, [data-testid="stMainBlockContainer"]{max-width:1240px;padding-top:2.4rem;padding-bottom:4rem}
html, body, [data-testid="stApp"]{font-feature-settings:"tnum" 1, "ss02" 1}

/* ---- type ---- */
[data-testid="stMarkdownContainer"] h3{font-size:1.28rem;letter-spacing:-.005em;margin-top:.2rem}
[data-testid="stMarkdownContainer"] h4{font-size:1.08rem}
[data-testid="stCaptionContainer"], .stCaption{color:var(--ink-3) !important}
code{font-family:var(--mono)}

/* ---- page head ---- */
.ct-statusbar{display:flex;flex-wrap:wrap;align-items:stretch;border:1px solid var(--rule);border-radius:4px;
  background:var(--card);margin:0 0 30px 0;overflow:hidden}
.ct-statusbar .ct-cell{flex:1 1 auto;display:flex;flex-direction:column;gap:5px;padding:9px 16px;border-right:1px solid var(--rule-2);min-width:0}
.ct-statusbar .ct-cell:last-child{border-right:0;margin-left:auto;text-align:right}
@media (max-width:1280px){.ct-statusbar .ct-cell:last-child{display:none}.ct-statusbar .ct-cell:nth-last-child(2){border-right:0}}
.ct-statusbar .ct-k{font:500 10px/1 var(--mono);letter-spacing:.12em;text-transform:uppercase;color:var(--ink-3)}
.ct-statusbar .ct-v{font:500 13px/1.2 var(--sans);color:var(--ink);white-space:nowrap}
.ct-statusbar .ct-cell.is-off{background:var(--red-bg)}
.ct-statusbar .ct-cell.is-off .ct-v{color:var(--red)}
.ct-led{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:7px;vertical-align:1px;background:var(--green)}
.ct-led.off{background:var(--red)} .ct-led.idle{background:var(--ink-3)} .ct-led.wait{background:var(--amber)}

.ct-eyebrow{font:500 11px/1.2 var(--mono);letter-spacing:.14em;text-transform:uppercase;color:var(--ink-3)}
.ct-eyebrow b{color:var(--ink);font-weight:500}
.ct-title{font-family:var(--serif);font-weight:600;font-size:2.15rem;line-height:1.12;letter-spacing:-.015em;
  color:var(--ink);margin:10px 0 10px 0;max-width:30ch}
.ct-lede{font-size:1.02rem;line-height:1.55;color:var(--ink-2);max-width:72ch;margin:0 0 6px 0}
.ct-pagehead{padding-bottom:22px;margin-bottom:26px;border-bottom:1px solid var(--rule)}

/* ---- section heads ---- */
.ct-section{margin:30px 0 12px 0}
.ct-section .ct-h{font-family:var(--serif);font-weight:600;font-size:1.32rem;letter-spacing:-.01em;color:var(--ink);margin:4px 0 2px 0}
.ct-section .ct-note{color:var(--ink-3);font-size:.92rem;max-width:80ch}

/* ---- tags ---- */
.ct-tag{display:inline-flex;align-items:center;gap:6px;min-height:22px;padding:2px 8px;margin:2px 6px 2px 0;border-radius:3px;
  font:500 11.5px/1.25 var(--mono);letter-spacing:.01em;border:1px solid transparent;vertical-align:middle;white-space:nowrap}
.ct-green{background:var(--green-bg);color:var(--green)}
.ct-amber{background:var(--amber-bg);color:var(--amber)}
.ct-red{background:var(--red-bg);color:var(--red)}
.ct-blue{background:var(--blue-bg);color:var(--blue)}
.ct-violet{background:var(--ai-bg);color:var(--ai)}
.ct-grey{background:transparent;color:var(--ink-2);border-color:var(--rule)}
.ct-tag.ct-dot::before{content:"";width:6px;height:6px;border-radius:50%;background:currentColor;flex:none}

/* provenance marks: who produced this block */
.ct-prov{display:inline-flex;align-items:center;gap:8px;white-space:nowrap;max-width:100%;padding:3px 8px;margin:0 8px 8px 0;border-radius:3px;
  font:500 10.5px/1.3 var(--mono);letter-spacing:.1em;text-transform:uppercase;vertical-align:middle}
.ct-prov i{font-style:normal;letter-spacing:.02em;text-transform:none;opacity:.8}
.ct-prov-rules{background:var(--ink);color:var(--paper)}
.ct-prov-ai{border:1px dashed var(--ai);color:var(--ai);background:transparent}
.ct-prov-human{background:var(--green-bg);color:var(--green);border:1px solid rgba(45,106,79,.35)}
.ct-prov-evidence{border:1px solid var(--rule);color:var(--ink-2);background:var(--card)}

/* ---- panels (keyed st.container) ---- */
[class*="st-key-ctp-"]{padding:16px 18px 10px 18px;border-radius:4px;background:var(--card);border:1px solid var(--rule)}
[class*="st-key-ctp-ai"]{border:1px dashed var(--ai);background:#FBFAFC}
[class*="st-key-ctp-rules"]{border-left:3px solid var(--ink)}
[class*="st-key-ctp-human"]{border-left:3px solid var(--green)}
[class*="st-key-ctp-danger"]{border:1px solid rgba(168,50,30,.45);background:var(--red-bg)}
[class*="st-key-ctp-quiet"]{background:transparent}
[class*="st-key-ctp-danger"] [data-testid="stAlertContainer"]{background:transparent;padding-left:0;padding-right:0}
[class*="st-key-ctp-danger"] [data-testid="stCaptionContainer"], [class*="st-key-ctp-danger"] .stCaption{color:var(--red) !important;font-weight:500;font-size:.92rem}
[class*="st-key-ctp-danger"] [data-testid="stCode"] pre, [class*="st-key-ctp-danger"] pre{background:#FFFDFB !important;border:1px solid rgba(168,50,30,.35);border-left:3px solid var(--red)}

/* ---- figures (custom metric ledger) ---- */
.ct-figs{display:grid;grid-template-columns:repeat(var(--n,4),minmax(0,1fr));border-top:1px solid var(--ink);margin:6px 0 4px 0}
.ct-fig{padding:12px 16px 14px 0;border-bottom:1px solid var(--rule)}
.ct-fig + .ct-fig{padding-left:16px;border-left:1px solid var(--rule-2)}
.ct-fig .ct-k{font:500 10.5px/1.3 var(--mono);letter-spacing:.1em;text-transform:uppercase;color:var(--ink-3)}
.ct-fig .ct-n{font:500 2rem/1.1 var(--sans);letter-spacing:-.02em;color:var(--ink);margin-top:8px;font-variant-numeric:tabular-nums}
.ct-fig .ct-n small{font-size:.95rem;color:var(--ink-3);font-weight:400;margin-left:4px;letter-spacing:0}
.ct-fig .ct-s{font-size:.82rem;color:var(--ink-3);margin-top:4px;line-height:1.35}
.ct-figs.compact .ct-n{font-size:1.3rem;white-space:nowrap}
.ct-fig.red .ct-n{color:var(--red)} .ct-fig.amber .ct-n{color:var(--amber)} .ct-fig.green .ct-n{color:var(--green)}

/* ---- story (home) ---- */
.ct-story{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:0;margin:8px 0 6px 0}
.ct-act{position:relative;padding:20px 18px 18px 0}
.ct-act + .ct-act{padding-left:18px}
.ct-act::before{content:"";position:absolute;left:0;right:0;top:0;height:2px;background:var(--rule)}
.ct-act.done::before{background:var(--ink)}
.ct-act.next::before{background:linear-gradient(90deg,var(--amber) 0 40%,var(--rule) 40%)}
.ct-act .ct-num{font:500 12px/1 var(--mono);letter-spacing:.1em;color:var(--ink-3)}
.ct-act .ct-at{font-family:var(--serif);font-weight:600;font-size:1.12rem;line-height:1.25;color:var(--ink);margin:8px 0 10px 0}
.ct-act .ct-d{font-size:.9rem;color:var(--ink-2);line-height:1.45;margin-top:8px}
.ct-act .ct-who{font-size:.84rem;color:var(--ink-3);margin-top:8px;line-height:1.4}
.ct-act .ct-who b{color:var(--ink);font-weight:500}
.ct-act.wait .ct-at, .ct-act.wait .ct-d{color:var(--ink-3)}
.ct-pulse{position:relative;display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--amber);flex:none}
.ct-pulse::after{content:"";position:absolute;inset:-4px;border-radius:50%;border:1px solid var(--amber);
  opacity:0;animation:ct-ping 2.2s var(--ease-out) infinite}
@media (max-width:1100px){
  .ct-story{grid-template-columns:repeat(2,minmax(0,1fr));row-gap:8px}
  .ct-act:nth-child(3){padding-left:0}
  .ct-figs.n5{grid-template-columns:repeat(3,minmax(0,1fr))}
  .ct-figs.n5 .ct-fig:nth-child(4){padding-left:0;border-left:0}
}
@keyframes ct-ping{0%{transform:scale(.6);opacity:.7}70%,100%{transform:scale(1.6);opacity:0}}

/* hero */
.ct-hero{padding:6px 0 26px 0;border-bottom:1px solid var(--rule);margin-bottom:8px}
.ct-hero .ct-title{font-size:3.05rem;max-width:none;margin:16px 0 16px 0;line-height:1.05;letter-spacing:-.025em}
.ct-hero .ct-title em{font-style:normal;font-weight:500;color:var(--ink-3)}
.ct-hero .ct-lede{font-size:1.08rem;max-width:64ch}

/* tier ladder */
.ct-ladder{border-top:1px solid var(--ink)}
.ct-rung{display:grid;grid-template-columns:72px 1fr auto;gap:14px;align-items:baseline;padding:12px 0;border-bottom:1px solid var(--rule)}
.ct-rung .ct-t{font:500 12px/1 var(--mono);letter-spacing:.08em;color:var(--ink-3)}
.ct-rung .ct-rn{font-weight:500;color:var(--ink)}
.ct-rung .ct-rd{font-size:.86rem;color:var(--ink-3);margin-top:2px;line-height:1.4}
.ct-rung .ct-sig{font:500 12px/1 var(--mono);color:var(--ink-2);white-space:nowrap}
.ct-sig .ct-box{display:inline-block;width:10px;height:10px;border:1px solid var(--ink-2);margin-left:3px;vertical-align:-1px}
.ct-rung.blocked .ct-rn{color:var(--red)}
.ct-rung.blocked .ct-sig{color:var(--red);letter-spacing:.08em}

/* ---- key moments: Tier-3 block, quarantine (rare -> allowed to move) ---- */
.ct-blocked{position:relative;padding:22px 24px 20px 24px;border-radius:4px;border:1px solid var(--red);
  background:var(--red-bg);margin:6px 0 16px 0;animation:ct-rise 320ms var(--ease-out) both}
.ct-blocked .ct-stamp{display:inline-block;font:600 1.55rem/1 var(--mono);letter-spacing:.08em;color:var(--red);
  border:2px solid var(--red);padding:8px 12px 7px 12px;border-radius:3px;transform:rotate(-1.5deg);
  animation:ct-stamp 260ms var(--ease-out) 80ms both}
.ct-blocked .ct-bt{margin-top:14px;color:var(--ink);line-height:1.55;max-width:80ch}
.ct-blocked .ct-bt code{background:rgba(168,50,30,.1);color:var(--red);padding:1px 5px;border-radius:3px}
.ct-blocked .ct-bm{margin-top:8px;color:var(--ink-3);font-size:.86rem}
@keyframes ct-rise{from{opacity:0;transform:translateY(6px)}to{opacity:1;transform:none}}
@keyframes ct-stamp{from{opacity:0;transform:rotate(-1.5deg) scale(1.08)}to{opacity:1;transform:rotate(-1.5deg) scale(1)}}

/* ---- widgets ---- */
.stButton button, .stFormSubmitButton button, .stDownloadButton button{font-weight:500;letter-spacing:.005em;
  transition:transform 160ms var(--ease-out), background-color 150ms ease, border-color 150ms ease, color 150ms ease}
.stButton button:active, .stFormSubmitButton button:active, .stDownloadButton button:active{transform:scale(.97)}
[data-testid="stBaseButton-secondary"], [data-testid="stBaseButton-secondaryFormSubmit"]{background:var(--card)}
@media (hover:hover) and (pointer:fine){
  [data-testid="stBaseButton-primary"]:hover, [data-testid="stBaseButton-primaryFormSubmit"]:hover{background:#2C3644 !important;border-color:#2C3644 !important;color:#fff !important}
  [data-testid="stBaseButton-secondary"]:hover, [data-testid="stBaseButton-secondaryFormSubmit"]:hover{border-color:var(--ink) !important;color:var(--ink) !important}
}
[data-baseweb="tab-list"]{gap:22px;border-bottom:1px solid var(--rule)}
[data-baseweb="tab"]{padding-left:0 !important;padding-right:0 !important}
[data-baseweb="tab"] p{font-size:.93rem !important;font-weight:500}
[data-baseweb="tab"][aria-selected="false"] p{color:var(--ink-3)}
[data-testid="stExpander"] details{background:var(--card);border-color:var(--rule)}
[data-testid="stExpander"] summary p{font-size:.95rem}
[data-testid="stForm"]{background:var(--card);border-color:var(--rule)}
[data-testid="stVerticalBlockBorderWrapper"]{border-color:var(--rule)}
[data-testid="stMetric"] [data-testid="stMetricLabel"] p{font:500 10.5px/1.3 var(--mono) !important;letter-spacing:.1em;text-transform:uppercase;color:var(--ink-3)}
[data-testid="stMetricValue"]{font-variant-numeric:tabular-nums}
[data-testid="stAlertContainer"]{border-radius:4px}
hr{border-color:var(--rule) !important}

/* ---- sidebar ---- */
[data-testid="stSidebar"]{border-right:1px solid #0E1115}
[data-testid="stSidebar"] .block-container, [data-testid="stSidebarContent"]{padding-top:0}
[data-testid="stSidebarHeader"]{height:2.2rem;min-height:2.2rem}
.ct-brand{padding:2px 0 18px 0;border-bottom:1px solid #2B323C;margin-bottom:18px}
.ct-brand .ct-mark{display:flex;align-items:center;gap:10px}
.ct-brand .ct-glyph{width:26px;height:26px;border:1.5px solid #E9E6DE;border-radius:3px;position:relative;flex:none}
.ct-brand .ct-glyph::before{content:"";position:absolute;left:5px;right:5px;top:5px;height:1.5px;background:#E9E6DE;
  box-shadow:0 5px 0 #E9E6DE, 0 10px 0 #8D99A8}
.ct-brand .ct-name{font-family:var(--serif);font-size:1.18rem;font-weight:600;color:#F3F1EB;letter-spacing:-.005em;line-height:1.1}
.ct-brand .ct-sub{font:500 10px/1.4 var(--mono);letter-spacing:.14em;text-transform:uppercase;color:#8D99A8;margin-top:3px}
.ct-side-k{font:500 10px/1 var(--mono);letter-spacing:.14em;text-transform:uppercase;color:#7F8A98;margin:20px 0 8px 2px}
.ct-me{padding:12px 14px;border:1px solid #2E3540;border-radius:4px;background:#1C2128;margin-top:8px}
.ct-me .ct-mn{color:#F3F1EB;font-weight:500}
.ct-me .ct-mt{color:#9AA4B1;font-size:.85rem;margin-top:2px}
.ct-me .ct-me-tags{margin-top:10px}
.ct-me .ct-tag{background:#262D36;color:#D5D1C7;border-color:#38404B}
.ct-me .ct-tag.ct-ent{background:#E9E6DE;color:#161A20;border-color:#E9E6DE}
[data-testid="stSidebar"] [data-testid="stPageLink"] a{padding:5px 8px;border-radius:3px;margin:0 -8px;transition:background-color 150ms ease}
[data-testid="stSidebar"] [data-testid="stPageLink"] a p{color:#C4C9D1;font-size:.93rem}
[data-testid="stSidebar"] [data-testid="stPageLink"] a[aria-current="page"], [data-testid="stSidebar"] [data-testid="stPageLink-NavLink"][aria-current="page"]{background:#262D36}
[data-testid="stSidebar"] [data-testid="stPageLink"] a[aria-current="page"] p{color:#FFFFFF}
@media (hover:hover) and (pointer:fine){[data-testid="stSidebar"] [data-testid="stPageLink"] a:hover{background:#20262E}}
.ct-side-foot{margin-top:26px;padding-top:14px;border-top:1px solid #2B323C;color:#7F8A98;font-size:.78rem;line-height:1.5}

/* ---- misc ---- */
.ct-muted{color:var(--ink-3);font-size:.9rem}
.ct-kv{display:grid;grid-template-columns:max-content 1fr;gap:6px 18px;font-size:.93rem;margin:4px 0 10px 0}
.ct-kv dt{font:500 10.5px/1.9 var(--mono);letter-spacing:.1em;text-transform:uppercase;color:var(--ink-3)}
.ct-kv dd{margin:0;color:var(--ink)}
.ct-arrow{font:500 1.05rem/1 var(--mono);color:var(--ink)}
.ct-arrow s{color:var(--ink-3);text-decoration-thickness:1px}

/* ================= identity v2: matches presentation/index.html ================= */
:root{
  --ink:#141412; --ink-2:#3D3C38; --ink-3:#66645C; --paper:#F4F2EC; --paper-2:#E9E6DD; --card:#FAF8F3;
  --rule:#CFCBC0; --rule-2:#E0DCD2;
  --red:#B0301C; --red-bg:#F6DED6; --amber:#8A5C06; --amber-bg:#F3E6C8; --green:#0F4D3A; --green-bg:#D9E5DD;
  --verm:#D9402A; --ochre:#C98A12; --green-hi:#8FC7AC;
  --serif:"Archivo","Bahnschrift","Segoe UI",sans-serif;
  --sans:"Archivo","Bahnschrift","Segoe UI",sans-serif;
  --hatch:repeating-linear-gradient(135deg,currentColor 0 1.4px,transparent 1.4px 4.6px);
}
.ct-title,.ct-section .ct-h,.ct-act .ct-at,.ct-brand .ct-name,.ct-rung .ct-rn{font-stretch:74%;font-weight:760 !important;letter-spacing:-.01em}
.ct-title{font-size:2.5rem;line-height:1.02}
.ct-section .ct-h{font-size:1.55rem}
.ct-act .ct-at{font-size:1.3rem}
/* labels: plain small caps-free text instead of tracked mono */
.ct-eyebrow,.ct-statusbar .ct-k,.ct-fig .ct-k,.ct-side-k,.ct-act .ct-num,.ct-rung .ct-t,.ct-kv dt,
[data-testid="stMetric"] [data-testid="stMetricLabel"] p{font-family:var(--sans) !important;font-weight:650 !important;
  font-stretch:88%;letter-spacing:.01em !important;text-transform:none !important;font-size:13px !important}
.ct-fig .ct-n{font-family:var(--sans);font-stretch:70%;font-weight:760;font-size:2.4rem}
.ct-figs{border-top:3px solid var(--ink)}
.ct-tag{font-family:var(--sans);font-weight:650;font-size:12.5px;font-stretch:92%;border-radius:2px}
.ct-ladder{border-top:3px solid var(--ink)}
/* source marks: solid = rules, hatched = AI draft, dot = people */
.ct-prov{font:650 13.5px/1 var(--sans) !important;font-stretch:92%;letter-spacing:.01em !important;text-transform:none !important;
  background:none !important;border:none !important;padding:4px 0 !important;color:var(--ink) !important;gap:8px}
.ct-prov::before{content:"";width:13px;height:13px;flex:none}
.ct-prov-rules::before{background:var(--ink)}
.ct-prov-ai::before{background:var(--hatch);outline:1.5px solid currentColor;outline-offset:-1.5px}
.ct-prov-human{color:var(--green) !important} .ct-prov-human::before{background:var(--green);border-radius:50%}
.ct-prov-evidence::before{border:1.5px solid var(--ink-3)}
.ct-prov i{opacity:.72;font-weight:500}
/* panels: ruled tops instead of side tabs and dashed boxes */
[class*="st-key-ctp-"]{border-radius:0;background:var(--card);border:1px solid var(--rule)}
[class*="st-key-ctp-ai"]{border:1px solid var(--rule);padding-left:30px;
  background:repeating-linear-gradient(135deg,#9B988E 0 1.2px,transparent 1.2px 5px) left top / 10px 100% no-repeat, var(--card)}
[class*="st-key-ctp-rules"]{border:1px solid var(--rule);border-top:3px solid var(--ink)}
[class*="st-key-ctp-human"]{border:1px solid var(--rule);border-top:3px solid var(--green)}
[class*="st-key-ctp-danger"]{border:1px solid rgba(176,48,28,.45);border-top:3px solid var(--verm);background:var(--red-bg)}
[data-testid="stForm"],[data-testid="stExpander"] details{border-radius:0}
/* sidebar: warm black */
[data-testid="stSidebar"]{border-right:1px solid #000}
.ct-brand{border-bottom-color:#34332E}
.ct-brand .ct-logos{display:flex;align-items:center;gap:10px;margin-bottom:12px}
.ct-brand .ct-logos img{height:38px;width:auto;display:block;background:#F4F2EC;padding:4px;border-radius:2px}
.ct-brand .ct-logos span{color:#A9A598}
.ct-brand .ct-name{font-family:var(--sans);font-size:1.55rem;color:#F1EEE6;line-height:1}
.ct-brand .ct-sub{font:500 12px/1.4 var(--sans);letter-spacing:.01em;text-transform:none;color:#A9A598;margin-top:5px}
.ct-side-k{color:#A9A598}
.ct-me{border-color:#34332E;background:#1D1D1A;border-radius:0}
.ct-me .ct-tag{background:#262622;color:#DAD6CC;border-color:#3A3934}
.ct-me .ct-tag.ct-ent{background:#F1EEE6;color:#121210;border-color:#F1EEE6}
[data-testid="stSidebar"] [data-testid="stPageLink"] a p{color:#CFCBBF}
[data-testid="stSidebar"] [data-testid="stPageLink"] a[aria-current="page"], [data-testid="stSidebar"] [data-testid="stPageLink-NavLink"][aria-current="page"]{background:#262622;border-radius:0}
@media (hover:hover) and (pointer:fine){[data-testid="stSidebar"] [data-testid="stPageLink"] a:hover{background:#1D1D1A}}
[data-testid="stSidebar"] [data-testid="stExpander"] details{background:#1D1D1A !important;border-color:#34332E !important;color:#F1EEE6 !important}
[data-testid="stSidebar"] [data-testid="stExpander"] summary{background:#1D1D1A !important;color:#F1EEE6 !important}
[data-testid="stSidebar"] [data-testid="stExpander"] summary p,[data-testid="stSidebar"] [data-testid="stExpander"] summary svg{color:#F1EEE6 !important;fill:#F1EEE6 !important}
[data-testid="stSidebar"] [data-testid="stExpander"] summary:hover{background:#262622 !important}
.ct-side-foot{border-top-color:#34332E;color:#8E8A7E}
/* overview cover */
.ct-cover{display:grid;grid-template-columns:1.15fr 1fr;gap:40px;align-items:stretch;padding:4px 0 26px 0;border-bottom:1px solid var(--rule);margin-bottom:8px}
.ct-cover .ct-top{grid-column:1 / -1;display:flex;justify-content:space-between;align-items:center;padding-bottom:12px;border-bottom:2px solid var(--ink)}
.ct-cover .ct-logos{display:flex;align-items:center;gap:16px}
.ct-cover .ct-logos img{height:64px;width:auto;display:block}
.ct-cover .ct-logos span{color:var(--ink-3);font-size:20px}
.ct-cover .ct-meta{font:500 14px/1.35 var(--sans);color:var(--ink-3);text-align:right}
.ct-cover .ct-meta b{color:var(--ink);font-weight:700}
.ct-cover h1.ct-big,.ct-cover .ct-big{font:800 6.4rem/.86 var(--sans) !important;font-stretch:62% !important;letter-spacing:-.025em;margin:18px 0 18px 0;color:var(--ink);padding:0}
.ct-cover .ct-pitch{font-size:1.18rem;line-height:1.45;color:var(--ink-2);max-width:40ch}
.ct-cover .ct-pitch b{color:var(--ink);font-weight:650}
.ct-cover .ct-legend{display:flex;gap:20px;margin-top:18px}
.ct-art{background:var(--green);color:#F1EEE6;padding:22px 24px;display:flex;flex-direction:column;min-height:330px}
.ct-art .ct-k{font:650 13px var(--sans);color:var(--green-hi)}
.ct-art .ct-t{font:760 1.45rem/1.1 var(--sans);font-stretch:78%;margin-top:6px}
.ct-art .ct-plot{position:relative;flex:1;margin-top:34px;border-bottom:2px solid #F1EEE6;display:flex;align-items:flex-end;justify-content:space-between;padding:0 6px}
.ct-art .ct-bar{position:relative;width:15%;background:var(--verm)}
.ct-art .ct-bar span{position:absolute;left:0;right:0;top:-22px;text-align:center;font:600 13px var(--mono);color:#F1EEE6;white-space:nowrap;margin:0 -8px}
@media (max-width:1280px){
  .ct-cover{grid-template-columns:1fr;gap:22px}
  .ct-art{min-height:280px}
  .ct-cover .ct-pitch{max-width:60ch}
}
.ct-art .ct-line{position:absolute;left:0;right:0;border-top:2px dashed var(--ochre)}
.ct-art .ct-line b{position:absolute;right:0;top:-21px;font:650 12px var(--sans);color:#F0C062}
.ct-art .ct-foot{display:flex;justify-content:space-between;font:500 12px var(--mono);color:var(--green-hi);margin-top:8px}
/* integration + benefits pages */
.ct-intg{display:grid;grid-template-columns:1fr 54px 1.05fr 54px 1fr;margin-top:10px}
.ct-stack{display:flex;flex-direction:column;gap:10px;justify-content:center}
.ct-sys{border:1.5px solid var(--ink);padding:10px 12px;background:var(--card);display:grid;grid-template-columns:auto 1fr;gap:2px 12px;align-items:center}
.ct-sys img{height:34px;width:auto;grid-row:span 2}
.ct-sys b{font:760 1.02rem/1.1 var(--sans);font-stretch:82%}
.ct-sys span{font-size:.85rem;color:var(--ink-3)}
.ct-pipe{display:flex;flex-direction:column;justify-content:center;align-items:center;font:650 12px var(--sans);color:var(--ink-3);text-align:center;gap:4px}
.ct-pipe i{font-style:normal;font:700 26px/1 var(--sans);color:var(--ink)}
.ct-hub{background:var(--ink);color:var(--paper);padding:18px 20px;display:flex;flex-direction:column;justify-content:center}
.ct-hub .ct-k{font:650 13px var(--sans);color:#B9B5A9}
.ct-hub h3{font:760 1.6rem/1.05 var(--sans);font-stretch:74%;margin:6px 0 10px 0;color:var(--paper);padding:0}
.ct-hub p{margin:0 0 8px 0;font-size:.9rem;line-height:1.45;color:#D9D5CA}
.ct-team{background:var(--green);color:#F1EEE6;padding:10px 12px}
.ct-team b{font:760 1.02rem/1.1 var(--sans);font-stretch:82%;display:block}
.ct-team span{font-size:.85rem;color:#CFE3D8}
.ct-nowrite{margin:16px 0 4px 0;display:flex;align-items:center;gap:12px;font:650 1rem var(--sans);color:var(--red)}
.ct-nowrite::before{content:"";width:40px;border-top:3px solid var(--verm);flex:none}
.ct-ent{border-top:3px solid var(--ink);padding-top:12px}
.ct-ent .ct-eh{display:flex;align-items:center;gap:12px;min-height:52px}
.ct-ent .ct-eh img{height:48px;width:auto}
.ct-ent .ct-eh b{font:760 1.35rem/1.05 var(--sans);font-stretch:78%}
.ct-ent .ct-role{color:var(--ink-3);font-size:.9rem;margin:6px 0 8px 0}
.ct-ent ul{margin:0;padding-left:18px} .ct-ent li{margin:4px 0;color:var(--ink-2);font-size:.95rem;line-height:1.4}
.ct-proj{background:var(--paper-2);padding:12px 14px;margin-top:12px}
.ct-proj .ct-k{font:650 13px var(--sans);color:var(--amber)}
.ct-proj .ct-v{font:800 2.5rem/1 var(--sans);font-stretch:68%;margin-top:4px}
.ct-proj p{margin:6px 0 0 0;font-size:.85rem;line-height:1.4;color:var(--ink-3)}
.ct-joint{margin-top:16px;padding:14px 18px;background:var(--green);color:#F1EEE6;display:flex;gap:18px;align-items:center}
.ct-joint .ct-v{font:800 2.2rem/1 var(--sans);font-stretch:68%;color:#F0C062;white-space:nowrap}
.ct-joint p{margin:0;font-size:.95rem;line-height:1.45}
.ct-brief{grid-template-columns:150px 1fr;gap:8px 18px;margin:2px 0 6px 0}
.ct-brief dd{line-height:1.45}
.ct-ref{font:600 11px var(--mono);color:var(--ink-3);vertical-align:super;margin-left:1px}
.ct-joint .ct-ref{color:#BFD9CB}
/* guided view */
.ct-welcome{background:var(--card);border:1px solid var(--rule);border-left:4px solid var(--green);padding:18px 22px;margin:10px 0 14px 0}
.ct-welcome .ct-wk{font:650 12.5px/1 var(--sans);color:var(--green);letter-spacing:.02em;margin-bottom:6px}
.ct-welcome .ct-wt{font:760 1.35rem/1.15 var(--sans);font-stretch:78%;color:var(--ink);margin-bottom:8px}
.ct-welcome ul{margin:0;padding-left:18px;color:var(--ink-2);font-size:.95rem;line-height:1.5}
.ct-welcome li{margin:4px 0}
.ct-guards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:8px 0 14px 0}
.ct-guard{background:var(--card);border:1px solid var(--rule);border-top:3px solid var(--green);padding:12px 14px}
.ct-guard .ct-gt{font:700 .95rem/1.2 var(--sans);color:var(--ink);margin-bottom:4px}
.ct-guard .ct-gt span{color:var(--green);margin-right:5px}
.ct-guard .ct-gd{font-size:.86rem;line-height:1.4;color:var(--ink-3)}
.ct-nextbar{background:var(--paper-2);border:1px solid var(--rule);border-left:4px solid var(--amber);padding:12px 16px;margin:8px 0 12px 0}
.ct-nextbar.done{border-left-color:var(--green);background:var(--green-bg)}
.ct-nextbar b{color:var(--ink)}
.ct-demo-card{background:var(--card);border:1.5px solid var(--ink);border-left:5px solid var(--green);padding:18px 22px;margin:10px 0 14px 0}
.ct-demo-k{font:650 12px/1 var(--mono);letter-spacing:.08em;text-transform:uppercase;color:var(--green);margin-bottom:6px}
.ct-demo-t{font:760 1.35rem/1.15 var(--sans);font-stretch:78%;color:var(--ink);margin-bottom:6px}
.ct-demo-p{font-size:.96rem;line-height:1.45;color:var(--ink-2);margin:0}
.ct-happened{background:var(--green-bg);border:1px solid rgba(15,77,58,.3);border-left:4px solid var(--green);padding:12px 16px;margin:0 0 12px 0}
.ct-happened .ct-hk{font:650 12px/1 var(--sans);color:var(--green);margin-bottom:4px}
.ct-happened .ct-ht{font:700 1rem/1.25 var(--sans);color:var(--ink);margin-bottom:6px}
.ct-happened ul{margin:0;padding-left:18px;font-size:.9rem;line-height:1.45;color:var(--ink-2)}
.ct-happened .ct-hn{margin-top:8px;font-size:.9rem;color:var(--ink)}
@media (max-width:1100px){.ct-guards{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (max-width:640px){.ct-guards{grid-template-columns:1fr}}

@media (prefers-reduced-motion: reduce){
  .ct-pulse::after{animation:none}
  .ct-blocked, .ct-blocked .ct-stamp{animation:ct-fade 200ms ease both}
  .stButton button:active, .stFormSubmitButton button:active, .stDownloadButton button:active{transform:none}
}
@keyframes ct-fade{from{opacity:0}to{opacity:1}}
</style>
"""

_COLOR_OK = {"green", "amber", "red", "blue", "violet", "grey"}


def inject_css() -> None:
    st.markdown(_CSS, unsafe_allow_html=True)


def esc(s: Any) -> str:
    return html.escape("" if s is None else str(s), quote=True)


_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+\-.!|<>~$:=^])")


def md_escape(s: Any) -> str:
    """Escape markdown so untrusted text renders literally inside st.markdown (no HTML enabled)."""
    return _MD_SPECIAL.sub(r"\\\1", "" if s is None else str(s))


def plain(s: Any) -> None:
    """Render untrusted prose as literal text in the normal font (markdown escaped, no HTML)."""
    text = "" if s is None else str(s)
    paras = [p for p in re.split(r"\n\s*\n", text) if p.strip()]
    st.markdown("\n\n".join(md_escape(p.replace("\n", " ")) for p in paras) or "—")


def code_block(text: Any, language: str | None = None) -> None:
    try:
        st.code("" if text is None else str(text), language=language, wrap_lines=True)
    except TypeError:  # older Streamlit without wrap_lines
        st.code("" if text is None else str(text), language=language)


@functools.lru_cache(maxsize=16)
def _logo_uri(name: str) -> str | None:
    for ext, mime in ((".svg", "image/svg+xml"), (".png", "image/png"), (".jpg", "image/jpeg"), (".webp", "image/webp")):
        p = LOGO_DIR / f"{name}{ext}"
        if p.is_file():
            return f"data:{mime};base64," + base64.b64encode(p.read_bytes()).decode("ascii")
    return None


def logo(name: str, alt: str) -> str:
    """<img> for an official logo in presentation/assets, or a plain text label if the file is missing."""
    uri = _logo_uri(name)
    if not uri:
        return f"<b class='ct-tag ct-grey'>{esc(alt)}</b>"
    return f"<img src='{uri}' alt='{esc(alt)}'>"


def html_block(markup: str) -> None:
    """Render trusted layout HTML (every dynamic value inside must already be esc()'d)."""
    st.markdown(markup, unsafe_allow_html=True)


def badge(text: Any, color: str = "grey", tooltip: str | None = None, dot: bool = False) -> str:
    color = color if color in _COLOR_OK else "grey"
    t = f' title="{esc(tooltip)}"' if tooltip else ""
    d = " ct-dot" if dot else ""
    return f'<span class="ct-tag ct-{color}{d}"{t}>{esc(text)}</span>'


def badges(*items: str) -> None:
    st.markdown(" ".join(i for i in items if i), unsafe_allow_html=True)


# ---- provenance marks ------------------------------------------------------------------
_PROV_TIP = {
    "rules": "Deterministic rules over the data. Reproducible; no AI involved.",
    "ai": "Written by an AI model. Advisory only: it cannot change scores, statuses or configuration.",
    "human": "A named person decided this, with a written reason.",
    "evidence": "Source records the decision is based on.",
}


def prov(kind: str, label: str, note: str | None = None) -> str:
    kind = kind if kind in _PROV_TIP else "evidence"
    n = f" <i>{esc(note)}</i>" if note else ""
    return f'<span class="ct-prov ct-prov-{kind}" title="{esc(_PROV_TIP[kind])}">{esc(label)}{n}</span>'


AI_TAG = "advisory"


def ai_tag(text: str = AI_TAG) -> str:
    return prov("ai", "AI draft", text)


def rules_tag(text: str = "deterministic") -> str:
    return prov("rules", "Rules", text)


def human_tag(text: str = "decision") -> str:
    return prov("human", "Human", text)


def evidence_tag(text: str | None = None) -> str:
    return prov("evidence", "Evidence", text)


_PANEL_SEQ = "_ct_panel_seq"


@contextmanager
def panel(kind: str = "plain", key: str | None = None) -> Iterator[None]:
    """A bordered block styled by kind: ai (dashed), rules (ink rule), human, danger, plain, quiet."""
    if key is None:
        n = st.session_state.get(_PANEL_SEQ, 0) + 1
        st.session_state[_PANEL_SEQ] = n
        key = str(n)
    with st.container(key=f"ctp-{kind}-{re.sub(r'[^A-Za-z0-9_-]', '-', key)}"):
        yield


def section(title: str, eyebrow: str | None = None, note: str | None = None) -> None:
    e = f"<div class='ct-eyebrow'>{esc(eyebrow)}</div>" if eyebrow else ""
    n = f"<div class='ct-note'>{esc(note)}</div>" if note else ""
    html_block(f"<div class='ct-section'>{e}<div class='ct-h'>{esc(title)}</div>{n}</div>")


def figures(items: list[dict], compact: bool = False) -> None:
    """A ledger row of key numbers. items: {label, value, note?, tone?: red|amber|green, unit?}."""
    cells = []
    for it in items:
        tone = it.get("tone") or ""
        unit = f"<small>{esc(it['unit'])}</small>" if it.get("unit") else ""
        note = f"<div class='ct-s'>{esc(it['note'])}</div>" if it.get("note") else ""
        cells.append(f"<div class='ct-fig {esc(tone)}'><div class='ct-k'>{esc(it['label'])}</div>"
                     f"<div class='ct-n'>{esc(it['value'])}{unit}</div>{note}</div>")
    cls = f"ct-figs n{len(items)}" + (" compact" if compact else "")
    html_block(f"<div class='{cls}' style='--n:{len(items)}'>{''.join(cells)}</div>")


def kv(pairs: list[tuple[str, Any]]) -> None:
    rows = "".join(f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in pairs if v not in (None, ""))
    html_block(f"<dl class='ct-kv'>{rows}</dl>")


TIER_COLOR = {0: "grey", 1: "blue", 2: "amber", 3: "red"}


def tier_badge(tier: int | None) -> str:
    if tier is None:
        return ""
    try:
        info = policy.tier_info(int(tier))
        name = info["name"]
        desc = info["description"]
    except Exception:  # noqa: BLE001
        name, desc = "", ""
    return badge(f"Tier {tier} · {name}", TIER_COLOR.get(int(tier), "grey"), desc)


def tier_meaning(tier: int | None) -> str:
    try:
        return policy.tier_info(int(tier))["description"]
    except Exception:  # noqa: BLE001
        return ""


# status -> (label, colour)
_STATUS = {
    # approval requests
    "pending": ("pending — awaiting 1st sign-off", "amber"),
    "awaiting_second_approval": ("awaiting 2nd sign-off", "amber"),
    "executed": ("approved · executed", "green"),
    "rejected": ("rejected", "grey"),
    "execution_failed": ("approved · execution failed", "red"),
    "canary_failed": ("CANARY FAILED — known-bad approved", "red"),
    "canary_passed": ("canary passed — correctly rejected", "green"),
    "withdrawn": ("withdrawn", "grey"),
    # generic case statuses
    "open": ("open", "amber"),
    "manual_review": ("manual review (AI off)", "amber"),
    "awaiting_decision": ("awaiting human decision", "amber"),
    # surveillance
    "referred": ("referred to enforcement", "red"),
    "dismissed": ("dismissed", "grey"),
    "kyc_rereview_requested": ("KYC re-review requested", "blue"),
    # kyc
    "approved": ("approved", "green"),
    "returned_for_correction": ("returned for correction", "amber"),
    "edd_open": ("high risk — EDD open", "red"),
    # regulatory
    "analysed": ("analysed", "blue"),
    "integrity_alert": ("INTEGRITY ALERT — quarantined", "red"),
    "proposals_submitted": ("proposals submitted", "blue"),
    # config rows
    "active": ("active", "green"),
    "proposed": ("proposed", "amber"),
    "superseded": ("superseded", "grey"),
    # docs
    "clean": ("clean", "green"),
    "quarantined": ("QUARANTINED", "red"),
    "released": ("released by Tier-2", "amber"),
}

# Text colours for status cells in dataframes (applied by table() through a pandas Styler)
_CELL_COLOR = {"green": GREEN, "amber": AMBER, "red": RED, "blue": BLUE, "violet": AI_COLOR, "grey": "#6E6A60"}
CHIP = "● "
_CHIP_TONES: dict[str, str] = {}


def chip(label: str, color: str) -> str:
    """Plain-text status cell for dataframes; table() colours it."""
    text = f"{CHIP}{label}"
    _CHIP_TONES[text] = color
    return text


def can_see_canaries(user_id: str | None) -> bool:
    return users.role_of(user_id) in policy.canary_visible_roles()


def mask_status(status: str | None, viewer: str | None) -> str | None:
    """Reviewers must never learn which requests were canaries."""
    if status is None or can_see_canaries(viewer):
        return status
    return {"canary_failed": "executed", "canary_passed": "rejected"}.get(status, status)


def status_label(status: str | None, viewer: str | None = None) -> tuple[str, str]:
    s = mask_status(status, viewer) if viewer is not None else status
    if s is None:
        return ("—", "grey")
    return _STATUS.get(s, (str(s).replace("_", " "), "grey"))


def status_badge(status: str | None, viewer: str | None = None) -> str:
    label, color = status_label(status, viewer)
    return badge(label, color, dot=True)


def status_chip(status: str | None, viewer: str | None = None) -> str:
    """Plain-text chip for dataframes (dot + label, coloured by table())."""
    label, color = status_label(status, viewer)
    return chip(label, color)


SEVERITY_COLOR = {"high": "red", "medium": "amber", "low": "green"}


def severity_badge(sev: str | None) -> str:
    if not sev:
        return ""
    return badge(f"severity {sev}", SEVERITY_COLOR.get(sev, "grey"))


def fmt_ts(ts: Any) -> str:
    if not ts:
        return ""
    s = str(ts).replace("T", " ")
    s = re.sub(r"\+00:00$", " UTC", s)
    return s


def who(actor: str | None) -> str:
    if actor is None:
        return ""
    if users.is_agent(actor):
        return users.display_name(actor)
    if actor == "system":
        return "System"
    u = users.get_user(actor)
    if u:
        return f"{u['name']} ({u['title']}, {u['entity']})"
    return str(actor)


def role_label(role: str | None) -> str:
    if not role:
        return ""
    try:
        return policy.role_label(role)
    except Exception:  # noqa: BLE001
        return role


# --------------------------------------------------------------------------- data frames
def _cell(v: Any) -> Any:
    if isinstance(v, (dict, list, tuple, set)):
        try:
            return json.dumps(v if not isinstance(v, set) else sorted(v), default=str, ensure_ascii=False)
        except Exception:  # noqa: BLE001
            return str(v)
    return v


def df(rows: Iterable[dict] | pd.DataFrame, columns: list[str] | None = None) -> pd.DataFrame:
    """Arrow-safe DataFrame: nested values -> JSON strings, mixed object columns -> str."""
    frame = rows.copy() if isinstance(rows, pd.DataFrame) else pd.DataFrame(list(rows))
    if columns:
        for c in columns:
            if c not in frame.columns:
                frame[c] = None
        frame = frame[columns]
    for c in frame.columns:
        if frame[c].dtype == object:
            frame[c] = frame[c].map(lambda v: None if v is None else (_cell(v) if not isinstance(v, str) else v))
            frame[c] = frame[c].map(lambda v: None if v is None else str(v))
    return frame


def _chip_style(v: Any) -> str:
    if isinstance(v, str) and v.startswith(CHIP):
        tone = _CHIP_TONES.get(v)
        if tone:
            return f"color: {_CELL_COLOR.get(tone, '#6E6A60')}; font-weight: 500"
    return ""


def table(rows: Iterable[dict] | pd.DataFrame, columns: list[str] | None = None,
          rename: dict[str, str] | None = None, height: int | None = None, empty: str = "Nothing to show.") -> None:
    frame = df(rows, columns)
    if frame.empty:
        st.caption(empty)
        return
    if rename:
        frame = frame.rename(columns=rename)
    data: Any = frame
    chip_cols = [c for c in frame.columns
                 if (pd.api.types.is_object_dtype(frame[c]) or pd.api.types.is_string_dtype(frame[c]))
                 and frame[c].map(lambda v: isinstance(v, str) and v.startswith(CHIP)).any()]
    if chip_cols and len(frame) <= 2000:
        try:
            data = frame.style.map(_chip_style, subset=chip_cols)
        except Exception:  # noqa: BLE001 - styling is cosmetic
            data = frame
    kwargs: dict[str, Any] = {"hide_index": True, "use_container_width": True}
    if height:
        kwargs["height"] = height
    try:
        st.dataframe(data, **kwargs)
    except TypeError:
        kwargs.pop("use_container_width", None)
        st.dataframe(data, **kwargs)


# --------------------------------------------------------------------------- flash + actions
def flash(msg: str, kind: str = "success") -> None:
    st.session_state.setdefault(FLASH_KEY, []).append((kind, msg))


def show_flash() -> None:
    msgs = st.session_state.pop(FLASH_KEY, [])
    for kind, msg in msgs:
        {"success": st.success, "error": st.error, "warning": st.warning, "info": st.info}.get(kind, st.info)(msg)


class ActionFailed(Exception):
    pass


def safe_call(fn: Callable, *args, **kwargs) -> tuple[bool, Any]:
    """Run fn; show governance errors as friendly messages. Returns (ok, result_or_None)."""
    try:
        return True, fn(*args, **kwargs)
    except approvals.ProhibitedActionError as exc:
        st.error(f"BLOCKED — Tier 3 (prohibited in this system): {exc}")
    except llm_gateway.AIDisabledError as exc:  # incl. approvals.AIDisabledError (agent filing while AI off)
        st.warning(f"AI is switched off (kill switch). AI agents cannot analyse or file; work in manual mode. "
                   f"Details: {exc}")
    except approvals.ApprovalError as exc:
        st.error(f"Refused by policy: {exc}")
    except PermissionError as exc:
        st.error(f"Not permitted: {exc}")
    except (ValueError, KeyError, LookupError) as exc:
        msg = exc.args[0] if isinstance(exc, KeyError) and exc.args else exc
        st.error(f"{msg}")
    except Exception as exc:  # noqa: BLE001 - the UI must never crash during a live demo
        st.error(f"Unexpected error ({type(exc).__name__}): {exc}")
    return False, None


def run_action(fn: Callable, *args, success: str | Callable[[Any], str] | None = None, **kwargs) -> Any:
    """safe_call + flash + rerun on success. On failure the error stays visible where it was raised."""
    ok, res = safe_call(fn, *args, **kwargs)
    if ok:
        if success:
            msg = success(res) if callable(success) else success
            if msg:
                flash(msg)
        st.rerun()
    return res


def reason_form(key: str, buttons: list[tuple[str, str]], *, label: str = "Reason (mandatory)",
                placeholder: str = "Why? This is recorded with your name in the audit log.",
                extra: Callable[[], Any] | None = None) -> tuple[str | None, str, Any]:
    """A form with a reason text-area and one or more submit buttons.
    buttons: [(value, label)]; the first is styled primary. Returns (clicked_value | None, reason, extra_value)."""
    n = policy.min_reason_length()
    clicked = None
    with st.form(key, clear_on_submit=False, border=True):
        extra_val = extra() if extra else None
        reason = st.text_area(label, key=f"{key}__reason", placeholder=placeholder, height=90)
        st.caption(f"At least {n} characters, signed with your name. Enforced by the governance core, "
                   "not just this screen.")
        cols = st.columns(max(1, len(buttons)))
        for i, (value, text) in enumerate(buttons):
            with cols[i]:
                if st.form_submit_button(text, type="primary" if i == 0 else "secondary",
                                         use_container_width=True):
                    clicked = value
    return clicked, reason or "", extra_val


def tabs(labels: list[str], key: str):
    """st.tabs that remembers the selected tab across reruns, so a button inside a tab (approve,
    build evidence pack, ...) doesn't bounce the presenter back to the first tab and hide the result."""
    try:
        return st.tabs(labels, key=key, on_change="rerun")
    except TypeError:  # older Streamlit without tab state
        return st.tabs(labels)


def link_to(page_key: str, label: str, icon: str | None = None) -> None:
    """st.page_link with a plain-text fallback (e.g. in tests that run a single page)."""
    page = PAGES.get(page_key, page_key)
    try:
        st.page_link(page, label=label, icon=icon)
    except Exception:  # noqa: BLE001
        st.caption(f"→ {label}")


# --------------------------------------------------------------------------- sidebar + header
def current_user_id() -> str:
    uid = st.session_state.get(USER_KEY)
    if not users.is_human(uid):
        uid = DEFAULT_USER
        st.session_state[USER_KEY] = uid
    return uid


def current_user() -> dict:
    return users.get_user(current_user_id())


def _on_user_change() -> None:
    st.session_state[USER_KEY] = st.session_state.get(_USER_WIDGET, DEFAULT_USER)


def is_guided() -> bool:
    mode = st.session_state.get(VIEW_MODE_KEY)
    if mode not in ("guided", "full"):
        mode = "guided"
        st.session_state[VIEW_MODE_KEY] = mode
    return mode == "guided"


def _on_view_change() -> None:
    st.session_state[VIEW_MODE_KEY] = st.session_state.get(_VIEW_WIDGET, "guided")


_NAV = [
    ("The case", [("home", "Overview"), ("regulatory", "01  Regulatory change"),
                  ("surveillance", "02  Market surveillance"), ("kyc", "03  KYC review")]),
    ("Controls", [("approvals", "Approvals"), ("audit", "Audit & evidence"), ("config", "Config & policy")]),
    ("The proposal", [("fit", "How it fits in"), ("benefits", "What each institution gets")]),
    ("Try it yourself", [("lab", "Presenter lab")]),
]

_GUIDED_NAV = [
    ("Walkthrough", [("home", "Overview"), ("regulatory", "01  Policy update"),
                     ("surveillance", "02  Market surveillance"), ("kyc", "03  KYC review"),
                     ("approvals", "Approvals")]),
    ("Business case", [("benefits", "What each institution gets"), ("fit", "How it fits in")]),
]

_TECH_NAV = [("audit", "Audit & evidence"), ("config", "Config & policy"), ("lab", "Presenter lab")]


def sidebar() -> dict:
    uid = current_user_id()
    guided = is_guided()
    all_users = users.list_users()
    ids = [u["id"] for u in all_users]
    st.session_state[_USER_WIDGET] = uid
    st.session_state[_VIEW_WIDGET] = "guided" if guided else "full"
    try:
        mine = approvals.pending_count_for(uid)
    except Exception:  # noqa: BLE001
        mine = 0
    u = users.get_user(uid)
    with st.sidebar:
        html_block("<div class='ct-brand'><div class='ct-logos'>" + logo("psx-logo", "PSX") + "<span>×</span>"
                   + logo("nccpl-logo", "NCCPL") + "</div><div class='ct-name'>Control Tower</div>"
                   "<div class='ct-sub'>A proposal for PSX and NCCPL</div></div>")
        html_block("<div class='ct-side-k' style='margin-top:0'>Experience</div>")
        st.radio(
            "Experience",
            ["guided", "full"],
            key=_VIEW_WIDGET,
            on_change=_on_view_change,
            horizontal=True,
            label_visibility="collapsed",
            format_func=lambda m: "Guided" if m == "guided" else "Full console",
        )
        if guided:
            for group, items in _GUIDED_NAV:
                html_block(f"<div class='ct-side-k'>{esc(group)}</div>")
                for key, label in items:
                    if key == "approvals" and mine:
                        label = f"{label}  ·  {mine}"
                    link_to(key, label)
            with st.expander("Technical & deep dive", expanded=False):
                for key, label in _TECH_NAV:
                    link_to(key, label)
            with st.expander(f"Role: {u['name']} ({u['entity']})", expanded=False):
                st.selectbox("Acting as", ids, key=_USER_WIDGET, on_change=_on_user_change,
                             label_visibility="collapsed",
                             format_func=lambda i: f"{users.DEMO_USERS[i]['name']} — {users.DEMO_USERS[i]['title']}")
                st.caption(f"{u['title']} · {mine} awaiting me" if mine else f"{u['title']} · queue clear")
        else:
            html_block("<div class='ct-side-k'>Acting as</div>")
            st.selectbox("Acting as", ids, key=_USER_WIDGET, on_change=_on_user_change,
                         label_visibility="collapsed",
                         format_func=lambda i: f"{users.DEMO_USERS[i]['name']} — {users.DEMO_USERS[i]['title']}")
            html_block(
                f"<div class='ct-me'><div class='ct-mn'>{esc(u['name'])}</div>"
                f"<div class='ct-mt'>{esc(u['title'])}</div>"
                f"<div class='ct-me-tags'><span class='ct-tag ct-ent'>{esc(u['entity'])}</span>"
                f"<span class='ct-tag'>{esc(str(mine) + ' awaiting me' if mine else 'queue clear')}</span></div></div>")
            for group, items in _NAV:
                html_block(f"<div class='ct-side-k'>{esc(group)}</div>")
                for key, label in items:
                    if key == "approvals" and mine:
                        label = f"{label}  ·  {mine}"
                    link_to(key, label)
        html_block("<div class='ct-side-foot'>Demo sign-in switcher; production uses SSO + MFA.<br>"
                   "All people, tickers, documents and circulars are synthetic. Not affiliated with "
                   "PSX, NCCPL or SECP.</div>")
    return u


def status_bar(user: dict) -> None:
    ai_on = system.is_ai_enabled()
    mode = llm_gateway.get_mode()
    chain = audit.verify_chain()
    try:
        mine = approvals.pending_count_for(user["id"])
    except Exception:  # noqa: BLE001
        mine = 0
    if is_guided():
        ai_cell = (("", "<span class='ct-led'></span>AI active (drafts only)") if ai_on
                   else (" is-off", "<span class='ct-led off'></span>AI paused — manual mode"))
        guard_cell = (("", "<span class='ct-led'></span>✓ All safeguards enforced") if chain["ok"]
                      else (" is-off", "<span class='ct-led off'></span>✗ Audit alert"))
        queue_txt = (f"<span class='ct-led wait'></span>{mine} awaiting review" if mine
                     else "<span class='ct-led idle'></span>Queue clear")
        html_block(
            "<div class='ct-statusbar'>"
            f"<div class='ct-cell{ai_cell[0]}'><span class='ct-k'>AI status</span><span class='ct-v'>{ai_cell[1]}</span></div>"
            f"<div class='ct-cell{guard_cell[0]}'><span class='ct-k'>Safeguards</span><span class='ct-v'>{guard_cell[1]}</span></div>"
            f"<div class='ct-cell'><span class='ct-k'>Approvals</span><span class='ct-v'>{queue_txt}</span></div>"
            "</div>")
    else:
        ai_cell = (("", "<span class='ct-led'></span>AI agents enabled") if ai_on
                   else (" is-off", "<span class='ct-led off'></span>AI DISABLED — manual mode"))
        mode_txt = {"mock": "mock · offline", "live": "live · OpenRouter"}.get(mode, str(mode))
        chain_txt = (f"<span class='ct-led'></span>✓ intact · {chain['checked']} records" if chain["ok"]
                     else f"<span class='ct-led off'></span>✗ BROKEN at seq {esc(chain['first_bad_seq'])}")
        chain_cls = "" if chain["ok"] else " is-off"
        queue_txt = (f"<span class='ct-led wait'></span>{mine} awaiting you" if mine
                     else "<span class='ct-led idle'></span>nothing awaiting you")
        html_block(
            "<div class='ct-statusbar'>"
            f"<div class='ct-cell{ai_cell[0]}'><span class='ct-k'>AI agents</span><span class='ct-v'>{ai_cell[1]}</span></div>"
            f"<div class='ct-cell'><span class='ct-k'>Model gateway</span><span class='ct-v'>LLM: {esc(mode_txt)}</span></div>"
            f"<div class='ct-cell{chain_cls}'><span class='ct-k'>Audit chain</span><span class='ct-v'>{chain_txt}</span></div>"
            f"<div class='ct-cell'><span class='ct-k'>Approvals</span><span class='ct-v'>{queue_txt}</span></div>"
            f"<div class='ct-cell'><span class='ct-k'>Signed in</span><span class='ct-v'>{esc(user['name'])} · "
            f"{esc(user['entity'])}</span></div>"
            "</div>")
    if not ai_on:
        st.warning("AI is switched off (kill switch). Rules still detect and score; nothing is drafted or filed "
                   "by AI. People work in manual mode.")


def header(title: str, subtitle: str | None, user: dict, eyebrow: str | None = None) -> None:
    status_bar(user)
    e = f"<div class='ct-eyebrow'>{esc(eyebrow)}</div>" if eyebrow else ""
    s = f"<p class='ct-lede'>{esc(subtitle)}</p>" if subtitle else ""
    html_block(f"<div class='ct-pagehead'>{e}<div class='ct-title'>{esc(title)}</div>{s}</div>")


def page_setup(title: str, subtitle: str | None = None, *, eyebrow: str | None = None,
               tab_title: str | None = None, show_header: bool = True) -> dict:
    """Call first on every page. Returns the acting user dict."""
    st.set_page_config(page_title=f"{tab_title or title} · Control Tower", page_icon="▣", layout="wide")
    init()
    inject_css()
    st.session_state[_PANEL_SEQ] = 0
    user = sidebar()
    if show_header:
        header(title, subtitle, user, eyebrow)
    else:
        status_bar(user)
    show_flash()
    return user


# --------------------------------------------------------------------------- generic renderers
_LABELS = {
    "headline": "Headline", "narrative": "Narrative", "summary": "Summary", "rationale": "Rationale",
    "red_flags": "Red flags", "key_risks": "Key risks", "reviewer_checklist": "Reviewer checklist",
    "open_questions": "Open questions", "timeline": "Timeline", "confidence": "Confidence",
    "recommended_action": "Recommended action", "recommendation": "Recommendation",
}


def render_value(key: str, value: Any, depth: int = 0) -> None:
    label = _LABELS.get(key, key.replace("_", " ").capitalize())
    if value in (None, "", [], {}):
        return
    if isinstance(value, str):
        if len(value) > 140 or "\n" in value:
            st.markdown(f"**{md_escape(label)}**")
            plain(value)
        else:
            st.markdown(f"**{md_escape(label)}:** {md_escape(value)}")
    elif isinstance(value, (int, float, bool)):
        st.markdown(f"**{md_escape(label)}:** {md_escape(value)}")
    elif isinstance(value, list):
        st.markdown(f"**{md_escape(label)}**")
        if all(isinstance(x, dict) for x in value):
            table(value)
        else:
            st.markdown("\n".join(f"- {md_escape(x if not isinstance(x, (dict, list)) else json.dumps(x, default=str))}"
                                  for x in value))
    elif isinstance(value, dict):
        if depth >= 1:
            st.markdown(f"**{md_escape(label)}**")
            st.json(value, expanded=False)
        else:
            st.markdown(f"**{md_escape(label)}**")
            for k, v in value.items():
                render_value(k, v, depth + 1)


def render_dict(d: Any, order: list[str] | None = None, skip: Iterable[str] = ()) -> None:
    if not isinstance(d, dict):
        if d not in (None, "", [], {}):
            plain(d if isinstance(d, str) else json.dumps(d, default=str))
        return
    skip = set(skip)
    keys = [k for k in (order or []) if k in d] + [k for k in d if k not in (order or [])]
    for k in keys:
        if k in skip:
            continue
        render_value(k, d[k])


def decisions_table(decisions: list[dict], viewer: str | None = None) -> None:
    rows = [{"when": fmt_ts(d.get("ts")), "who": who(d.get("user_id")), "role": role_label(d.get("role")),
             "decision": chip("approve", "green") if d.get("decision") == "approve" else chip("reject", "red"),
             "why (reason)": d.get("reason")} for d in decisions or []]
    table(rows, empty="No human decisions recorded yet.")


def signoffs(req: dict) -> tuple[int, int | None]:
    required = None
    try:
        required = policy.required_signoffs(req["action_type"])
    except Exception:  # noqa: BLE001
        pass
    got = len({d["user_id"] for d in req.get("decisions") or []
               if d.get("decision") == "approve" and users.is_human(d.get("user_id"))})
    return got, required


def signoff_meter(req: dict) -> str:
    """Filled / empty boxes: how many human sign-offs exist versus required."""
    got, required = signoffs(req)
    if not required:
        return badge("no human sign-off path" if required is None else "no sign-off needed", "grey")
    boxes = "■" * min(got, required) + "□" * max(0, required - got)
    return badge(f"sign-offs {boxes} {got} of {required}", "green" if got >= required else "grey")


def entity_badges(req: dict) -> list[str]:
    """Cross-entity rule: e.g. a KYC re-review needs a PSX and an NCCPL approver."""
    req_e = req.get("required_entities") or []
    if not req_e:
        return []
    missing = req.get("missing_entities") or []
    out = [badge("needs sign-off from: " + " + ".join(req_e), "blue",
                 "Policy required_entities: the human approvals must jointly cover these organisations")]
    if missing and req.get("status") in approvals.OPEN_STATUSES:
        out.append(badge("still missing: " + ", ".join(missing), "amber"))
    elif not missing:
        out.append(badge("entities covered ✓", "green"))
    return out


def request_summary_line(req: dict, viewer: str) -> None:
    badges(tier_badge(req.get("tier")), status_badge(req.get("status"), viewer), signoff_meter(req),
           *entity_badges(req), badge(req.get("id"), "grey"))


def why_cannot_decide(req: dict, user_id: str) -> str | None:
    """Policy pre-check (core decide() enforces it again)."""
    fn = getattr(approvals, "_can_decide", None)
    if fn is None:
        return None
    try:
        return fn(req, user_id)
    except Exception:  # noqa: BLE001
        return None


def open_statuses() -> tuple[str, ...]:
    return tuple(approvals.OPEN_STATUSES)


def count_events(event_type: str) -> int:
    with db.connect() as conn:
        r = conn.execute("SELECT COUNT(*) AS n FROM audit_log WHERE event_type = ?", (event_type,)).fetchone()
    return int(r["n"]) if r else 0


def visible_events(events: list[dict], viewer: str) -> list[dict]:
    if can_see_canaries(viewer):
        return events
    return [e for e in events if e.get("event_type") not in CANARY_EVENTS]


def mask_request(req: dict | None, viewer: str) -> dict | None:
    """redact_for_viewer + status masking for non-canary roles."""
    r = approvals.redact_for_viewer(req, viewer)
    if r is None or can_see_canaries(viewer):
        return r
    r = dict(r)
    r["status"] = mask_status(r.get("status"), viewer)
    return r


def altair_theme(chart):
    """Apply the Control Tower look to an Altair chart."""
    return (chart.configure_view(strokeWidth=0)
            .configure_axis(labelFont="Archivo, Bahnschrift, sans-serif", titleFont="Archivo, Bahnschrift, sans-serif",
                            labelColor="#3D3C38", titleColor="#66645C", titleFontWeight=600, titleFontSize=12,
                            labelFontSize=12, gridColor="#E0DCD2", domainColor=RULE, tickColor=RULE)
            .configure_legend(labelFont="Archivo, Bahnschrift, sans-serif", labelColor="#3D3C38",
                              titleFont="Archivo, Bahnschrift, sans-serif")
            .configure_text(font="Archivo, Bahnschrift, sans-serif"))
