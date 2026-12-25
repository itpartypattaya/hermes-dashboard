"""Spend by model: requests, tokens and money of every model that answered in 30 days.

The rows are the cards above it cut by model: the same conditions, windows and pricing rule, so
the table adds up to them. A model that two settings claim stands under both, as it does in the
cards; what no setting describes is listed without a price and stays out of the money.
"""
from __future__ import annotations

from .common import active, connect_ro, esc, fmt_tok, fmt_usd, free_cond, num, primary_id, provider_cond, sec, sql_str, usage_from
from .config import current
from .gen_usage import AGG_SQL, agg_where, fresh_bill, tariff_only, usd_of
from .i18n import _

DAYS = 30
ROWS = 8
_SUMS = ("calls", "in_tok", "out_tok", "cache")


def usage_rows(db, cond: str, by: tuple) -> list[dict]:
    """Sums of AGG_SQL for the calls that match `cond`, one row per value of the columns `by`."""
    names = ", ".join(f"coalesce({c},'') {c}" for c in by)
    sql = AGG_SQL.replace("SELECT", f"SELECT {names},", 1) + " GROUP BY " + ", ".join(str(n + 1) for n in range(len(by)))
    return [dict(r) for r in db.execute(sql.format(source=usage_from(), cond=cond, active=active(), since="started_at"),
                                        (f"-{DAYS} days",))]


def cut(db, by: tuple, only: str = "1") -> list[tuple]:
    """[(entry of providers.paid or None, rows)]: the usage of 30 days as the cards divide it, cut by the columns `by`.
    A row has the sums, "owner" (empty for a free key and an unknown provider), "kind" and "usd" (None: not money
    we count). `only` narrows the rows and never the price: that is decided for the entry as a whole."""
    cfg = current()
    prim = cfg.get("providers.primary", {})
    pid = primary_id(cfg)
    own = "billing_provider=" + sql_str(pid)
    kind = "subscription" if prim.get("billing", "subscription") == "subscription" else "usage"

    def part(cond: str) -> list[dict]:
        return usage_rows(db, f"({cond}) AND ({only})", by)

    out = [(None, [dict(r, owner=str(prim.get("label") or pid), kind=kind, usd=None) for r in part(own)])]
    known = [own]
    for p in cfg.get("providers.paid", []):
        if not p.get("id"):
            continue
        cond = provider_cond(p)
        known.append(cond)
        # the card prices the entry as a whole; decided per row, the sum would drift away from it
        flat = tariff_only(agg_where(db, DAYS, cond))
        out.append((p, [dict(r, owner=str(p.get("label") or p["id"]), kind="paid", usd=usd_of(r, p, flat)) for r in part(cond)]))
    free = free_cond(cfg)
    out.append((None, [dict(r, owner="", kind="free", usd=None) for r in part(free)]))
    known.append(free)
    rest = "coalesce((" + " OR ".join(known) + "), 0) = 0"
    out.append((None, [dict(r, owner="", kind="unknown", usd=None) for r in part(rest)]))
    return out


def collect(db) -> tuple[list[dict], list[dict]]:
    """(rows, bills). A row has the sums of one model, "owner", "kind" and "usd", see cut().
    A bill is a provider whose real invoice replaces the estimate: {"owner", "usd": invoice - estimates}."""
    out: list[dict] = []
    bills: list[dict] = []
    for entry, rows in cut(db, ("model",)):
        out += rows
        bill = fresh_bill(entry) if entry else None
        if bill:
            bills.append({"owner": str(entry.get("label") or entry["id"]),
                          "usd": float(bill["usd_30d"]) - sum(r["usd"] for r in rows)})
    return sorted(out, key=lambda r: (-r["calls"], r["model"])), bills


def model_cell(r: dict) -> str:
    owner = r["owner"] or (_("free key") if r["kind"] == "free" else _("not described in the settings"))
    return f'{esc(r["model"] or _("model not named"))}<span class="sm">{esc(owner)}</span>'


def money(kind: str, usd) -> str:
    if usd is not None:
        return "≈" + fmt_usd(usd)
    return {"subscription": _("in the subscription"), "free": _("free"),
            "usage": _("billed by usage, not in the total")}.get(kind, "—")


def build() -> str:
    db = connect_ro()
    if db is None:
        return ""
    try:
        rows, bills = collect(db)
    finally:
        db.close()
    if not rows and not bills:
        return ""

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
    body += line(f'<b>{_("Total")}</b>', summed(rows), "≈" + fmt_usd(usd), ' class="sum"')
    head = "".join(f"<th>{h}</th>" for h in (_("Model"), _("Money"), _("Requests"), _("Input"), _("Answer"), _("From cache")))
    notes = [_("Money is what is paid on top of the subscription: an estimate, unless the provider's bill is loaded."),
             _("Helper requests (titles, pictures, review) are included."),
             _("A long chat counts on the day it first used the model: Hermes keeps no split by day.")]
    if any(r["kind"] == "unknown" for r in rows):
        notes.append(_("Models of a provider the settings do not describe have no price here and are not in the money."))
    return sec(_("Spend by model"), _("30 days · adds up to the cards of this tab"),
               f'<div class="card full"><div class="tw"><table class="jtab">{"<tr>" + head + "</tr>"}{body}</table></div>'
               f'<div class="algo" style="margin-top:12px">{" ".join(notes)}</div></div>', sec_id="models")
