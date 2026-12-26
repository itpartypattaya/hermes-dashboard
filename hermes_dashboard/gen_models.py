"""Spend by model: requests, tokens and money of every model that answered in the period.

The rows are the cards above it cut by model: the same conditions, windows and pricing rule, so
the table adds up to them. A model that two settings claim stands under both, as it does in the
cards; what no setting describes is listed without a price and stays out of the money.
"""
from __future__ import annotations

from .common import (connect_ro, esc, former_reserves, fmt_tok, fmt_usd, free_cond, num, on_free_key, price_of, primary, primary_cond, provider_cond,
                     provider_name, reserves, reserves_stated, sec, unlisted)
from . import periods
from .config import current
from .gen_usage import agg_where, has_plan, has_tariff, invoice, judge, main_entry, tariff_only, usage_rows
from .i18n import _

ROWS = 8
_SUMS = ("calls", "in_tok", "out_tok", "cache")


def cut(db, by: tuple, only: str = "1", days: int = 30) -> list[tuple]:
    """[(entry of providers.paid or None, rows)]: the usage of a period (0 = all time) as the cards divide it, cut by the columns `by`.
    A row has the sums, "owner" (empty for a free key and an unknown provider), "kind" (see gen_usage.judge(), or
    "unknown": the settings list the reserves and this provider is not there) and "usd" (None: not money we count).
    `only` narrows the rows and never the price: that is decided for the entry as a whole."""
    cfg = current()
    prim, stated = primary(cfg), reserves_stated(cfg)
    paid, free = reserves(cfg)

    def part(cond: str, more: tuple = ()) -> list[dict]:
        return usage_rows(db, f"({cond}) AND ({only})", by + more, days)

    def priced(entry: dict, cond: str) -> list[dict]:
        # the card prices the entry as a whole; decided per row, the sum would drift away from it
        own_word = entry.get("stated")
        flat = has_tariff(entry) and tariff_only(agg_where(db, days, cond if own_word else f"{cond} AND NOT included"))
        rows = [(r, *judge(r, entry, flat)) for r in part(cond, () if own_word else ("included",))]
        return [dict(r, owner=str(entry.get("label") or entry["id"]), kind=kind, usd=usd, tariff=has_tariff(entry)) for r, kind, usd in rows]

    main = main_entry(prim)
    out = [(main, priced(main, primary_cond(cfg))) if main else
           (None, _covered(prim, part(primary_cond(cfg), () if prim["billing_stated"] else ("included",))))]
    former = former_reserves(cfg)
    out += [(p, priced({**p, "stated": stated and not has_plan(p)}, provider_cond(p)))
            for p in paid + [e for e in former if e["billing"] == "usage"] if p.get("id")]
    if stated:
        out.append((None, [dict(r, owner="", kind="free", usd=None) for r in part(free_cond(cfg))]))
        if not cfg.get("providers.prices"):
            out.append((None, [dict(r, owner="", kind="unknown", usd=None) for r in part(unlisted(cfg))]))
            return out
    else:
        out += [(None, [dict(r, owner=f["provider"], kind=f["billing"], usd=None) for r in part(provider_cond(f))])
                for f in free + [e for e in former if e["billing"] != "usage"]]
    rest = []
    for r in part(unlisted(cfg), ("billing_provider", "included", "endpoint")):
        route = (r["billing_provider"], r["model"], r["url"], cfg)
        price = price_of(r["billing_provider"], r["url"], cfg, r["model"])
        kind, usd = judge(r, price) if price or not stated or on_free_key(*route) else ("unknown", None)
        rest.append(dict(r, owner="" if kind == "unknown" else provider_name(r["billing_provider"], r["url"]), kind=kind, usd=usd,
                         tariff=has_tariff(price or {})))
    out.append((None, rest))
    return out


def _covered(prim: dict, rows: list[dict]) -> list[dict]:
    """Rows of a main model nobody bills by tokens. Where that is only what the last month shows, an older call may have cost money."""
    out = []
    for r in rows:
        kind, usd = (prim["billing"], None) if prim["billing_stated"] or r["included"] else judge(r)
        paid = kind == "paid" or kind == "noprice" and prim["billing"] == "subscription"
        out.append(dict(r, owner=prim["label"], kind=kind if paid else prim["billing"], usd=usd if paid else None, tariff=False))
    return out


def collect(db, days: int = 30) -> tuple[list[dict], list[dict]]:
    """(rows, bills). A row has the sums of one model, "owner", "kind" and "usd", see cut().
    A bill is a provider whose real invoice replaces the estimate: {"owner", "usd": invoice - estimates}."""
    out: list[dict] = []
    bills: list[dict] = []
    for entry, rows in cut(db, ("model",), days=days):
        out += rows
        bill = invoice(db, entry, days) if entry else None
        if bill:
            bills.append({"owner": str(entry.get("label") or entry["id"]),
                          "usd": bill["usd"] - sum(r["usd"] or 0 for r in rows)})
    return sorted(out, key=lambda r: (-r["calls"], r["model"])), bills


def model_cell(r: dict) -> str:
    owner = r["owner"] or {"free": _("free key"), "unknown": _("not described in the settings")}.get(r["kind"], "")
    return f'{esc(r["model"] or _("model not named"))}<span class="sm">{esc(owner)}</span>'


def money(kind: str, usd) -> str:
    if usd is not None:
        return "≈" + fmt_usd(usd)
    return {"subscription": _("in the subscription"), "free": _("free"), "local": _("own server"),
            "noprice": _("price unknown")}.get(kind, "—")


def build() -> str:
    db = connect_ro()
    if db is None:
        return ""
    try:
        found = periods.each("models", lambda days: collect(db, days))
    finally:
        db.close()
    return sec(_("Spend by model"), _("adds up to the cards of this tab"), periods.per(lambda days: _card(*found[days], days) if found[days] else periods.failed(days)), sec_id="models")


def _card(rows: list[dict], bills: list[dict], days: int) -> str:
    head = f'<div class="card full"><div class="cxpt">{esc(periods.name(days))}</div>'
    if not rows and not bills:
        return head + f'<div class="algo">{esc(_("No model was asked anything in this period."))}</div></div>'

    def line(label: str, r: dict, money: str, cls: str = "") -> str:
        # money second: on a phone the last columns are behind the edge
        return (f'<tr{cls}><td>{label}</td><td>{esc(money)}</td><td>{num(r["calls"])}</td><td>{fmt_tok(r["in_tok"])}</td>'
                f'<td>{fmt_tok(r["out_tok"])}</td><td class="muted">{fmt_tok(r["cache"])}</td></tr>')

    def summed(part: list[dict]) -> dict:
        return {k: sum(r[k] for r in part) for k in _SUMS}

    top, rest = rows[:ROWS], rows[ROWS:]
    body = "".join(line(model_cell(r), r, money(r["kind"], r["usd"])) for r in top)
    if rest:
        paid = [r["usd"] for r in rest if r["usd"] is not None]
        body += line(f'<span class="muted">{_("…{n} more models").format(n=len(rest))}</span>', summed(rest),
                     "≈" + fmt_usd(sum(paid)) if paid else "—")
    for b in bills:
        sign = "−" if b["usd"] < 0 else "+"
        body += (f'<tr><td class="muted">{_("Difference with the real bill of {p}").format(p=esc(b["owner"]))}</td>'
                 f'<td>{sign}{fmt_usd(abs(b["usd"]))}</td><td colspan="4"></td></tr>')
    usd = sum(r["usd"] or 0 for r in rows) + sum(b["usd"] for b in bills)
    blank = sum(r["no_price"] for r in rows if r["kind"] in ("noprice", "paid") and not r["tariff"])
    # nothing here has a price: "≈$0.00" would say that it cost nothing
    body += line(f'<b>{_("Total")}</b>', summed(rows), "≈" + fmt_usd(usd) if usd or bills or not blank else "—", ' class="sum"')
    titles = "".join(f"<th>{h}</th>" for h in (_("Model"), _("Money"), _("Requests"), _("Input"), _("Answer"), _("From cache")))
    notes = [_("Money is what is paid on top of the subscription: an estimate, unless the provider's bill is loaded.")
             if any(r["kind"] == "subscription" for r in rows) else _("Money is an estimate, unless the provider's bill is loaded."),
             _("Helper requests (titles, pictures, review) are included."),
             _("A long chat counts on the day it first used the model: Hermes keeps no split by day.")]
    if any(r["kind"] == "unknown" for r in rows):
        notes.append(_("Models of a provider the settings do not describe have no price here and are not in the money: add it to providers.paid or providers.free."))
    if blank:
        notes.append(_("Requests without a price, not in the money: {n}. Hermes does not know what these models cost.").format(n=num(blank)))
    return (f'{head}<div class="tw"><table class="jtab">{"<tr>" + titles + "</tr>"}{body}</table></div>'
            f'<div class="algo" style="margin-top:12px">{" ".join(notes)}</div></div>')
