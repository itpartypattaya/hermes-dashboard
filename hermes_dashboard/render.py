"""HTML skeleton of index.html: rail (sidebar), views, footer, scripts.

Everything the old bash heredoc did, but in Python: no `$`/backtick traps,
strings go through i18n, and the page is assembled from generator sections.
Every language is a static file of its own (index.html for the default language,
index.<lang>.html for the others) plus a small script that remembers the
choice in localStorage and redirects on first load.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path

from .common import esc
from .config import Config, current
from .i18n import HTML_LANG, RTL, _, name as lang_name

ASSETS = Path(__file__).parent.parent / "assets"
FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com">'
         '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
         '<link href="https://fonts.googleapis.com/css2?family=Unbounded:wght@300;700;900'
         '&family=Onest:wght@300;400;500;600;700&family=JetBrains+Mono:wght@400;500;700'
         '&display=swap" rel="stylesheet">')

# These are the only request a page makes to anything but your own server; without them the text is in the fonts of the system
# (assets/style.css), which is the point for a dashboard nobody else should know you are reading.


def fonts(cfg: Config) -> str:
    return FONTS if cfg.get("views.web_fonts", True) else ""


# Inside Hermes. The page holds what the agent did and said: whatever ends up in it can
# load nothing, send no request and run no script: ours carry a word that is new in every build.
POLICY = ("default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; img-src data:; "
          "base-uri 'none'; form-action 'none'")
# LONGEST in plugin/desktop/plugin.js is the address the frame opens, 2 MB of base64; a page over it stays blank
LONGEST_INSIDE = 2 * 1024 * 1024 * 3 // 4 - 2048
THEME_KEY = "hd-theme"
LANG_KEY = "hd-lang"
PERIOD_KEY = "hd-period"

_FAVICON_CACHE: dict[str, str] = {}
_MIME = {".ico": "image/x-icon", ".png": "image/png", ".svg": "image/svg+xml",
         ".gif": "image/gif", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}


def favicon_link(cfg: Config) -> str:
    """<link rel="icon"> as a data: URI.

    Inlined rather than referenced as a file because the same <head> is served
    from two places — the static out_dir and the settings server on another
    path — and a relative favicon.ico would 404 in one of them. agent.favicon
    is resolved in the agent home first, then next to the engine; empty or
    missing file = no icon at all (a broken <link> is worse than none).
    """
    rel = str(cfg.get("agent.favicon", "") or "")
    if not rel:
        return ""
    if rel in _FAVICON_CACHE:
        return _FAVICON_CACHE[rel]
    cands = [cfg.path_in_home(rel), ASSETS.parent / rel]
    out = ""
    # The file is copied into every page, so it has to be a picture: pointed at
    # `.env`, this setting used to publish the agent's keys to whoever reads them.
    mime = _MIME.get(Path(rel).suffix.lower())
    if mime is None:
        return ""
    for p in cands:
        # nothing outside the two documented places, whatever the setting says
        if not any(root in p.resolve().parents for root in (cfg.home.resolve(), ASSETS.parent.resolve())):
            continue
        try:
            raw = Path(p).read_bytes()
        except OSError:
            continue
        if len(raw) > 200_000:      # a huge icon on every page is a bug, not a design
            break
        out = ('<link rel="icon" type="' + mime + '" href="data:' + mime + ";base64,"
               + base64.b64encode(raw).decode("ascii") + '">')
        break
    _FAVICON_CACHE[rel] = out
    return out


def _svg(body: str) -> str:
    return ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
            'stroke-linecap="round" stroke-linejoin="round">' + body + '</svg>')


ICONS = {
    "over": _svg('<rect x="3" y="3" width="7" height="9"/><rect x="14" y="3" width="7" height="5"/>'
                 '<rect x="14" y="12" width="7" height="9"/><rect x="3" y="16" width="7" height="5"/>'),
    "cost": _svg('<path d="M12 2v20"/><path d="M17 6H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6"/>'),
    "mem": _svg('<path d="M12 3a4 4 0 0 0-4 4v1a3 3 0 0 0 0 6v2a4 4 0 0 0 8 0v-2a3 3 0 0 0 0-6V7a4 4 0 0 0-4-4z"/>'
                '<path d="M12 3v18"/>'),
    "cron": _svg('<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/>'),
    "cfg": _svg('<path d="M4 6h9M17 6h3M4 12h3M11 12h9M4 18h7M15 18h5"/><circle cx="15" cy="6" r="2"/>'
                '<circle cx="9" cy="12" r="2"/><circle cx="13" cy="18" r="2"/>'),
    "mmap": _svg('<circle cx="6" cy="6" r="2.5"/><circle cx="18" cy="7" r="2.5"/><circle cx="12" cy="18" r="2.5"/>'
                  '<path d="M8.3 6.4 15.5 6.9M7.2 8.2l3.6 7.6M16.9 9.3l-3.6 6.6"/>'),
    "map": _svg('<path d="M9 3 3 6v15l6-3 6 3 6-3V3l-6 3-6-3z"/><path d="M9 3v15M15 6v15"/>'),
    "set": _svg('<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.1 2.1'
                'M17 17l2.1 2.1M19.1 4.9L17 7M7 17l-2.1 2.1"/>'),
}


def read_style(name: str = "style.css") -> str:
    try:
        return (ASSETS / name).read_text(encoding="utf-8")
    except OSError:
        return ""


def view_list(cfg: Config) -> list[tuple[str, str]]:
    views = [("over", _("Overview")), ("cost", _("Cost")), ("mem", _("Memory")), ("cron", _("Automation"))]
    if cfg.get("views.memory_map", False):
        # off by default in a separate installation: the tab shows what the agent remembers, a choice to make, not a default.
        # Inside Hermes the build has looked by now whether there is a map
        views.insert(3, ("mmap", _("Memory map")))
    if cfg.get("views.config_map", True):
        views.append(("cfg", _("Config")))
    return views


def jss(s: str) -> str:
    """Escape a value for a JS string literal inside <script>.

    The language code reaches this from a query string on the settings server,
    so it is never trusted even after the whitelist upstream.
    """
    out = str(s).replace("\\", "\\\\").replace('"', '\\"').replace("'", "\\'")
    out = out.replace("<", "\\x3c").replace(">", "\\x3e")
    return "".join(c for c in out if c not in "\r\n\u2028\u2029")


def page_name(lang: str, cfg: Config, base: str = "index") -> str:
    return f"{base}.html" if lang == cfg.default_lang else f"{base}.{lang}.html"


def head(cfg: Config, title: str, lang: str, base: str = "index") -> str:
    """<head> with anti-FOUC theme + language redirect (only on the default page).

    `base` names the page family: index/connectors redirect to their own
    <base>.<lang>.html, the settings server switches language with ?lang=xx
    (it is a server, not a file), so it gets no redirect script.
    """
    langs = cfg.languages
    start = ('<script>try{var mt=localStorage.getItem("' + THEME_KEY + '")||'
             '(matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light");'
             'document.documentElement.setAttribute("data-theme",mt);'
             'var mp=localStorage.getItem("' + PERIOD_KEY + '");'
             'if(/^(7|30|0)$/.test(mp))document.documentElement.setAttribute("data-period",mp)}catch(e){}</script>')
    policy = ""
    if cfg.data:
        start, policy = "", f'<meta http-equiv="Content-Security-Policy" content="{POLICY.format(nonce=cfg.nonce)}">'
    redirect = ""
    side = ' dir="rtl"' if lang in RTL else ""
    if not cfg.data and len(langs) > 1 and base != "settings":
        # first load of the default page: honour a remembered language
        # Escaped for the same reason as cur= on the next line: a language code
        # is config data, and config data in a JS literal is still a literal.
        pages = ",".join('"' + jss(l) + '":"' + jss(page_name(l, cfg, base)) + '"' for l in langs)
        redirect = ('<script>try{var hl=localStorage.getItem("' + LANG_KEY + '"),cur="' + jss(lang) + '",'
                    'pg={' + pages + '};if(hl&&hl!==cur&&pg[hl]&&!location.hash.match(/nolang/)){'
                    'location.replace(pg[hl]+location.hash)}}catch(e){}</script>')
    return (
        f'<!doctype html><html lang="{esc(HTML_LANG.get(lang, lang))}"{side}><head><meta charset="utf-8">{policy}'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="robots" content="noindex, nofollow">'
        f'<title>{esc(title)}</title>' + favicon_link(cfg)
        + start + redirect + fonts(cfg) + f'<style>{read_style()}{read_style("embedded.css") if cfg.data else ""}</style></head>'
        + ("<body>" if cfg.data else '<body class="hasrail">')
    )


def view_head(cfg: Config, kick: str, title: str, text: str, meta: str = "") -> str:
    """The top of a view. Inside Hermes the title is the tab above the frame, and only what explains the numbers is left."""
    meta = f'<div class="meta">{meta}</div>' if meta else ""
    if cfg.data:
        return f'<div class="vh"><p>{text}</p>{meta}</div>'
    return f'<div class="vh"><div class="kick">{kick}</div><h1>{title}</h1><p>{text}</p>{meta}</div>'


def lang_switch(cfg: Config, lang: str, base: str = "index", link_prefix: str = "") -> str:
    langs = cfg.languages
    if len(langs) < 2:
        return ""
    items = ""
    for l in langs:
        on = " on" if l == lang else ""
        href = f"?lang={l}" if base == "settings" else link_prefix + page_name(l, cfg, base)
        items += f'<a class="lsw{on}" data-lang="{esc(l)}" href="{esc(href)}">{esc(lang_name(l))}</a>'
    return f'<div class="langsw">{items}</div>'


def rail(cfg: Config, lang: str, active_view: str, gw_dot: str, gw_txt: str, sync: str,
         sha: str, commit_full: str, current_page: str = "index", link_prefix: str = "") -> str:
    if cfg.data:
        return ""
    name = cfg.get("agent.name", "Hermes")
    glyph = cfg.get("agent.glyph", "◆")
    host = cfg.get("agent.host_label", "")
    nav = ""
    for key, lbl in view_list(cfg):
        if current_page == "index":
            on = ' class="on"' if key == active_view else ""
            nav += f'<button data-v="{key}"{on}>{ICONS[key]}{esc(lbl)}</button>'
        else:
            nav += f'<a href="{link_prefix}{page_name(lang, cfg)}#{key}">{ICONS[key]}{esc(lbl)}</a>'
    if cfg.get("views.connectors", True):
        cls = ' class="cur"' if current_page == "connectors" else ""
        conn = link_prefix + page_name(lang, cfg, "connectors")
        nav += f'<a{cls} href="{conn}">{ICONS["map"]}{esc(_("Capability map"))}</a>'
    pulse = "pip on" if gw_dot == "var(--ok)" else "pip"
    settings = cfg.get("paths.settings_url", "")
    if current_page == "settings":
        nav += f'<a class="cur" href="./">{ICONS["set"]}{esc(_("Settings"))}</a>'
    elif settings:
        nav += f'<a href="{esc(settings)}">{ICONS["set"]}{esc(_("Settings"))}</a>'
    return (
        '<aside class="rail">'
        f'<div class="brandbox"><div class="glyph">{esc(glyph)}</div><div class="nm"><b>{esc(name)}</b><span>{esc(host)}</span></div>'
        + f'<button class="tbtn" id="themeBtn" title="{esc(_("Toggle theme"))}" aria-label="{esc(_("Toggle theme"))}">🌙</button>'
        '</div>'
        + lang_switch(cfg, lang, current_page, link_prefix)
        + f'<nav>{nav}</nav>'
        '<div class="foot">'
        f'<span class="health"><span class="{pulse}" style="background:{gw_dot}"></span><b>Gateway {esc(gw_txt)}</b></span>'
        f'<span class="health"><span class="pip info"></span><b>{esc(_("Sync"))} {esc(sync)}</b></span>'
        f'<span class="health" title="{esc(commit_full)}"><span class="pip off"></span><b>{esc(_("Commit"))} {esc(sha)}</b></span>'
        '</div>'
        f'<div class="health" id="railHealth"><span class="{pulse}" style="background:{gw_dot}"></span><b>Gateway {esc(gw_txt)}</b></div>'
        '</aside>'
    )


# seven tabs on a phone leave a word about fifty pixels: these two may be divided there
LONG_TABS = {"Automatisierung": "Automati&shy;sierung", "Einstellungen": "Einstel&shy;lungen"}


def bottom_tabs(cfg: Config, lang: str, active_view: str, current_page: str = "index",
                link_prefix: str = "") -> str:
    if cfg.data:
        return ""
    tabs = ""
    for key, lbl in view_list(cfg):
        if current_page == "index":
            on = ' class="on"' if key == active_view else ""
            tabs += f'<button data-v="{key}"{on}>{ICONS[key]}{esc(lbl)}</button>'
        else:
            tabs += f'<a href="{link_prefix}{page_name(lang, cfg)}#{key}">{ICONS[key]}{esc(lbl)}</a>'
    if cfg.get("views.connectors", True):
        cls = ' class="on"' if current_page == "connectors" else ""
        conn = link_prefix + page_name(lang, cfg, "connectors")
        tabs += f'<a{cls} href="{conn}">{ICONS["map"]}{esc(_("Map"))}</a>'
    if current_page == "settings":
        tabs += f'<a class="on" href="./">{ICONS["set"]}{esc(_("Settings"))}</a>'
    for word, parts in LONG_TABS.items():
        tabs = tabs.replace(f">{word}</", f">{parts}</")
    return f'<nav class="segs">{tabs}</nav>'


SCRIPT = r"""
(function(){
  var reduce = matchMedia("(prefers-reduced-motion:reduce)").matches;
  var tb = document.getElementById("themeBtn");
  function ic(){ if(tb) tb.textContent = document.documentElement.getAttribute("data-theme") === "dark" ? "☀️" : "🌙"; }
  if(tb){ ic(); tb.onclick = function(){
    var d = document.documentElement, t = d.getAttribute("data-theme") === "dark" ? "light" : "dark";
    d.setAttribute("data-theme", t);
    try{ localStorage.setItem("__THEME_KEY__", t); }catch(e){}
    ic();
  }; }
  [].slice.call(document.querySelectorAll(".langsw a")).forEach(function(a){
    a.addEventListener("click", function(){ try{ localStorage.setItem("__LANG_KEY__", a.getAttribute("data-lang")); }catch(e){} });
  });
  var tiles = [].slice.call(document.querySelectorAll(".card, .kpi, .blk, .diagram, .ccard"));
  tiles.forEach(function(t){
    t.classList.add("tilebase");
    ["glow","rim"].forEach(function(c){ var s = document.createElement("span"); s.className = c; t.insertBefore(s, t.firstChild); });
  });
  if(!reduce && matchMedia("(pointer:fine)").matches){
    var pending = false, lx = 0, ly = 0;
    document.addEventListener("pointermove", function(e){
      document.body.classList.add("lit"); lx = e.clientX; ly = e.clientY;
      if(pending) return; pending = true;
      requestAnimationFrame(function(){
        pending = false;
        for(var i = 0; i < tiles.length; i++){
          var el = tiles[i];
          if(!el.offsetParent) continue;
          var r = el.getBoundingClientRect();
          if(r.bottom < -240 || r.top > innerHeight + 240) continue;
          el.style.setProperty("--mx", (lx - r.left) + "px");
          el.style.setProperty("--my", (ly - r.top) + "px");
        }
      });
    }, {passive:true});
  }
  // the period of the Cost tab: every card is there three times, style.css shows the chosen one
  var root = document.documentElement, choices = [].slice.call(document.querySelectorAll(".pers button"));
  function period(key){
    root.setAttribute("data-period", key);
    choices.forEach(function(b){ b.setAttribute("aria-pressed", String(b.dataset.period === key)); });
  }
  if(root.getAttribute("data-period")) period(root.getAttribute("data-period"));
  choices.forEach(function(b){
    b.addEventListener("click", function(){
      var at = b.getBoundingClientRect().top;
      period(b.dataset.period);
      if(window.hdFrame) hdFrame.period(b.dataset.period);
      else try{ localStorage.setItem("__PERIOD_KEY__", b.dataset.period); }catch(e){}
      // the cards above are of another height now: the button stays under the finger
      var moved = b.getBoundingClientRect().top - at;
      if(moved && window.hdFrame) hdFrame.shift(moved);
      else if(moved) scrollBy({top: moved, behavior: "instant"});
    });
  });
  // the calendar of the year: a finger has no pointer to rest on a day, so a touched one is named under it
  var year = document.querySelector(".yrg");
  if(year) year.addEventListener("click", function(e){ if(e.target.title) document.querySelector(".yrt").textContent = e.target.title; });
  var buttons = [].slice.call(document.querySelectorAll("[data-v]"));
  var views = [].slice.call(document.querySelectorAll(".view"));
  function replay(root){
    if(!root) return;
    root.querySelectorAll(".cols i, .dg .draw, .dg .node-in").forEach(function(el){
      var delay = el.style.animationDelay;
      el.style.animation = "none"; void el.getBoundingClientRect();
      el.style.animation = ""; el.style.animationDelay = delay;
    });
  }
  function show(key){
    views.forEach(function(v){ v.classList.toggle("on", v.id === "v-" + key); });
    buttons.forEach(function(b){ b.classList.toggle("on", b.dataset.v === key); });
    replay(document.getElementById("v-" + key));
    try{ history.replaceState(null, "", "#" + key); }catch(e){}
    if(window.hdFrame) hdFrame.shown(key);
  }
  buttons.forEach(function(b){
    b.addEventListener("click", function(){
      var key = b.dataset.v;
      if(document.startViewTransition && !reduce){ document.startViewTransition(function(){ show(key); }); }
      else { show(key); }
      scrollTo({top:0, behavior: reduce ? "auto" : "smooth"});
    });
  });
  // a link into another view: open it and bring the card into sight
  [].slice.call(document.querySelectorAll("a[data-go]")).forEach(function(a){
    a.addEventListener("click", function(e){
      if(e.ctrlKey || e.metaKey || e.shiftKey || !document.getElementById("v-" + a.dataset.go)) return;
      e.preventDefault();
      show(a.dataset.go);
      var at = document.getElementById(a.dataset.at);
      if(window.hdFrame) hdFrame.went(a.dataset.go, at || document.body);
      else if(at) at.scrollIntoView({block:"start", behavior:"instant"}); else scrollTo(0, 0);
    });
  });
  var h = (location.hash || "").replace("#","") || document.documentElement.getAttribute("data-view");
  if(h && document.getElementById("v-" + h)) show(h);
  if(window.hdFrame){
    hdFrame.show = function(key){ var v = document.getElementById("v-" + key); if(v) v.classList.contains("on") ? hdFrame.shown(key) : show(key); };
    views.forEach(function(v){ if(v.classList.contains("on")) hdFrame.shown(v.id.slice(2)); });
  }
  replay(document.querySelector(".view.on"));
})();
"""


# Inside Hermes the page has no address, no menu and no scrollbar of its own. It tells the plugin around the frame which tabs
# there are, how tall it is and where a link in it leads; it is told the theme and the tab to open, and says when it shows it: until
# then the plugin keeps the frame out of sight. See plugin/desktop/plugin.js.
FRAME_JS = r"""
(function(){
  var page = __PAGE__;
  var root = document.documentElement;
  function tell(m){ m.type = "hd-page"; parent.postMessage(m, "*"); }
  function height(){ return Math.ceil(document.body.getBoundingClientRect().height); }
  window.hdFrame = {
    went: function(key, el){ tell({view: key, at: Math.max(0, el.getBoundingClientRect().top - root.getBoundingClientRect().top), height: height()}); },
    shown: function(key){ tell({shown: key, height: height()}); },
    fresh: function(words){ tell({fresh: words}); },
    period: function(key){ tell({period: key}); },
    shift: function(moved){ tell({shift: moved, height: height()}); }
  };
  tell(page);
  root.style.overflow = "hidden";
  new ResizeObserver(function(){ tell({height: height()}); }).observe(document.body);
  document.addEventListener("click", function(e){
    var a = e.target.closest ? e.target.closest("a[href]") : null;
    var m = a && /^(index|connectors)(?:\.[\w-]+)?\.html(?:#([\w-]+))?$/.exec(a.getAttribute("href"));
    if(m){ e.preventDefault(); tell({page: m[1], view: m[2] || ""}); }
  });
  addEventListener("message", function(e){
    if(e.source !== parent || !e.data) return;
    if(e.data.type === "hd-theme" && /^(dark|light)$/.test(e.data.theme)) root.setAttribute("data-theme", e.data.theme);
    if(e.data.type === "hd-view" && hdFrame.show) hdFrame.show(String(e.data.view));
  });
})();
"""


def frame_script(cfg: Config, host: dict) -> str:
    """What the plugin draws above the page is in the words of the page: the tabs, whose page it is, how the gateway is."""
    tabs = view_list(cfg) + ([("connectors", _("Capability map"))] if cfg.get("views.connectors", True) else [])
    known = [str(cfg.get("agent.name"))] if (cfg.given.get("agent") or {}).get("name") else []
    if host["gwcls"] != "na":
        known.append("Gateway " + host["gwt"])
    page = {"tabs": tabs, "about": " · ".join(known), "ok": host["gwcls"] == "ok"}
    return FRAME_JS.replace("__PAGE__", json.dumps(page, ensure_ascii=False).replace("<", "\\u003c"))


def stale_note(built: str) -> str:
    """Hidden until the script finds that the build has stopped: a file from last week looks as healthy as a new one."""
    why = (_("Everything below is as of {t}. Press Refresh above.") if current().data else
           _("The build stopped, so everything below is as of {t}. See the dashboard log and the cron job that builds it."))
    return (f'<div class="stale" id="stale" hidden><b>{esc(_("This page is out of date"))}</b>: <span data-fresh></span>' + _(". ")
            + esc(why.format(t=built))
            + '</div>')


FRESH_JS = r"""
(function(){
  var built = __BUILT__, every = __EVERY__, words = __WORDS__;
  // three builds missed; without a known schedule, a day: nobody builds a dashboard less often
  var limit = every ? Math.max(3 * every, every + 30) : 26 * 60;
  function tick(){
    var m = Math.max(0, Math.floor((Date.now() / 1000 - built) / 60)), h = Math.floor(m / 60);
    var age = h >= 48 ? words.d.replace("{d}", Math.floor(h / 24)).replace("{h}", h % 24) : h ? words.h.replace("{h}", h) : words.m.replace("{m}", m);
    [].slice.call(document.querySelectorAll("[data-fresh]")).forEach(function(e){
      e.textContent = m ? words.ago.replace("{t}", age) : words.now;
      e.classList.toggle("old", m > limit);
    });
    if(typeof hdFrame !== "undefined") hdFrame.fresh(m ? words.ago.replace("{t}", age) : words.now);
    var note = document.getElementById("stale");
    if(note) note.hidden = m <= limit;
  }
  tick(); setInterval(tick, 60000);
})();
"""


def fresh_script(built: int, every: int) -> str:
    """How old the page is, by the clock of whoever reads it. `every`: minutes between builds, 0 = not known."""
    # the same words as common.duration()
    words = {"d": _("{d} d {h} h"), "h": _("{h} h"), "m": _("{m} min"), "ago": _("updated {t} ago"), "now": _("updated just now")}
    return (FRESH_JS.replace("__BUILT__", str(built)).replace("__EVERY__", str(every))
            .replace("__WORDS__", json.dumps(words, ensure_ascii=False).replace("<", "\\u003c")))


def script_tag(code: str) -> str:
    nonce = current().nonce
    return (f'<script nonce="{nonce}">' if nonce else "<script>") + code + "</script>"


def script(built: int | None = None, every: int = 0, host: dict | None = None) -> str:
    """`host`: what is known of the machine, for the plugin around the page. Its part goes first: the others speak through it."""
    frame = frame_script(current(), host) if current().data else ""
    fresh = "" if built is None else fresh_script(built, every)
    return script_tag(frame + fresh + SCRIPT.replace("__THEME_KEY__", THEME_KEY).replace("__LANG_KEY__", LANG_KEY)
                      .replace("__PERIOD_KEY__", PERIOD_KEY))


CONNECTORS_JS = """var q=document.getElementById('q'),btns=[].slice.call(document.querySelectorAll('.fbtn')),
cards=[].slice.call(document.querySelectorAll('.ccard')),secs=[].slice.call(document.querySelectorAll('.sec.filterable')),
empty=document.getElementById('empty'),filt='all';
function apply(){var term=q.value.trim().toLowerCase(),shown=0;
cards.forEach(function(c){var okF=filt==='all'||c.getAttribute('data-status')===filt;
var okQ=!term||c.textContent.toLowerCase().indexOf(term)>=0;var vis=okF&&okQ;c.style.display=vis?'':'none';if(vis)shown++;});
secs.forEach(function(s){var any=[].slice.call(s.querySelectorAll('.ccard')).some(function(c){return c.style.display!=='none';});s.style.display=any?'':'none';});
empty.style.display=shown?'none':'block';}
btns.forEach(function(b){b.onclick=function(){btns.forEach(function(x){x.classList.remove('on');});b.classList.add('on');filt=b.getAttribute('data-f');apply();};});
if(q){q.oninput=apply;}"""
