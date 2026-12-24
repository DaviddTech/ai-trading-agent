#!/usr/bin/env python3
"""Check which backtest trades were opened on days with unusual crowd attention.

Reads a trade list (CSV or JSON with `entry_time` and `pnl`) and compares it with
AssetFeed daily mention counts and Sentiment Index for one coin. Standard library
only. The key is read from the ASSETFEED_API_KEY environment variable.
"""

import argparse
import csv
import datetime as dt
import http.client
import json
import math
import os
import statistics
import sys
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.assetfeed.com/api/v2/get_chart_data"
DAYS = 7
SPIKE_RATIO = 1.5
# With five other days, a quiet weekend cannot pull the median below the weekdays.
MIN_OTHER_DAYS = 5


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: it would carry the key to another address."""

    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def fetch(coin, kind, key):
    query = urllib.parse.urlencode(
        {"class": "crypto", "identifier": coin, "kind": kind, "days": DAYS}
    )
    request = urllib.request.Request(
        f"{API}?{query}",
        headers={"Authorization": f"Bearer {key}", "User-Agent": "crowd-attention-check"},
    )
    try:
        with OPENER.open(request, timeout=30) as reply:
            body = json.load(reply)
    except urllib.error.HTTPError as error:
        try:
            detail = json.load(error)["error"]["message"]
        except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
            detail = error.reason
        raise SystemExit(f"AssetFeed answered {error.code} for {kind}: {detail}")
    except (OSError, http.client.HTTPException, ValueError) as error:
        raise SystemExit(f"Could not read {kind} from AssetFeed: {error}")
    try:
        if not body["success"]:
            raise SystemExit(f"AssetFeed did not return {kind} for {coin}.")
        # Only the Sentiment Index has a null value, on a day with too few posts.
        if kind == "index":
            return by_date(body["data"]["series"], highest=100, empty_allowed=True)
        return by_date(body["data"]["series"])
    except (KeyError, TypeError, ValueError, OverflowError):
        raise SystemExit(f"Unexpected AssetFeed reply for {kind}.")


def by_date(series, highest=math.inf, empty_allowed=False):
    days = {}
    for point in series:
        value = point["value"]
        usable = type(value) in (int, float) and math.isfinite(value) and 0 <= value <= highest
        if not (usable or (value is None and empty_allowed)):
            raise ValueError(value)
        days[str(point["date"])] = value
    return days


def utc_time(value):
    """Turn an ISO date or datetime, or a Unix time, into a UTC datetime."""
    text = str(value).strip()
    if text.isdigit():
        number = int(text)
        if number > 10**11:  # milliseconds
            number //= 1000
        return dt.datetime.fromtimestamp(number, dt.timezone.utc)
    moment = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        return moment.replace(tzinfo=dt.timezone.utc)
    return moment.astimezone(dt.timezone.utc)


def load_trades(path):
    with open(path, encoding="utf-8-sig", newline="") as handle:
        if path.lower().endswith(".json"):
            return json.load(handle)
        return list(csv.DictReader(handle))


def spike_days(mentions):
    """True or False per day; None when there is not enough to compare."""
    flags = {}
    for day, value in mentions.items():
        others = [v for d, v in mentions.items() if d != day]
        if len(others) < MIN_OTHER_DAYS:
            flags[day] = None
            continue
        usual = statistics.median(others)
        flags[day] = usual > 0 and value >= SPIKE_RATIO * usual
    return flags


def totals(rows):
    return {
        "trades": len(rows),
        "losses": sum(1 for row in rows if row["pnl"] < 0),
        "pnl": round(sum(row["pnl"] for row in rows), 8),
    }


def average_mood(rows):
    values = [row["mood"] for row in rows if row["mood"] is not None]
    if not values:
        return (None, 0)
    return (round(sum(values) / len(values), 1), len(values))


def check(trades, mentions, mood):
    if not mentions:
        raise SystemExit("AssetFeed returned no days for this coin.")
    first, last = min(mentions), max(mentions)
    flags = spike_days(mentions)
    report = {"first": first, "last": last, "total": len(trades)}
    report.update(before=0, after=0, no_data=0)
    checked = []
    ordered = []
    for number, trade in enumerate(trades, 1):
        try:
            moment = utc_time(trade["entry_time"])
            pnl = float(trade["pnl"])
            if not math.isfinite(pnl):
                raise ValueError(pnl)
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            raise SystemExit(f"Trade {number}: needs entry_time (date or time) and pnl (number).")
        ordered.append((moment, pnl))
    for moment, pnl in sorted(ordered):
        day = moment.date().isoformat()
        if day < first:
            report["before"] += 1
        elif day > last:
            report["after"] += 1
        elif flags.get(day) is None:
            report["no_data"] += 1
        else:
            checked.append(
                {
                    "day": day,
                    "pnl": pnl,
                    "spike": flags[day],
                    "mentions": mentions[day],
                    "mood": mood.get(day),
                }
            )
    run = best = []
    for row in checked:
        run = run + [row] if row["pnl"] < 0 else []
        if len(run) > len(best):
            best = run
    report["checked"] = checked
    report["spike"] = totals([row for row in checked if row["spike"]])
    report["other"] = totals([row for row in checked if not row["spike"]])
    report["run"] = {"length": len(best), "on_spike": sum(row["spike"] for row in best)}
    report["mood_losing"] = average_mood([row for row in checked if row["pnl"] < 0])
    report["mood_winning"] = average_mood([row for row in checked if row["pnl"] > 0])
    return report


def render(report, coin):
    lines = [
        f"Crowd attention check: {coin}",
        f"AssetFeed days: {report['first']} to {report['last']} (UTC)",
        f"Checked {len(report['checked'])} of {report['total']} trades",
        f"Not checked: {report['before']} opened before these days, {report['after']} after "
        f"them, {report['no_data']} on days with no comparison",
    ]
    if not report["checked"]:
        lines.append("No trade falls on a day that can be compared, so there is no finding.")
        return "\n".join(lines)
    for name, label in (("spike", "On attention spike days"), ("other", "On other days")):
        part = report[name]
        lines.append(
            f"{label}: {part['trades']} trades, {part['losses']} losing, total pnl {part['pnl']:g}"
        )
    run = report["run"]
    lines.append(
        f"Longest losing run among checked trades: {run['length']}, "
        f"of which {run['on_spike']} on spike days"
    )
    for name, label in (("mood_losing", "losing"), ("mood_winning", "winning")):
        value, count = report[name]
        text = "unknown" if value is None else f"{value:g} over {count} trades"
        lines.append(f"Average Sentiment Index on entry days of {label} trades: {text}")
    lines.append("")
    lines.append("day, mentions, spike, mood (0 very bearish, 100 very bullish), pnl")
    for row in report["checked"]:
        lines.append(
            f"{row['day']}, {row['mentions']}, {'attention spike' if row['spike'] else 'no'}, "
            f"{'mood unknown' if row['mood'] is None else row['mood']}, {row['pnl']:g}"
        )
    lines.append("")
    lines.append(
        "A week of data is a small sample. Day totals include hours after the entry, "
        "so this looks back at trades; it is not an entry filter or a trading signal."
    )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("trades", help="CSV or JSON file with entry_time and pnl")
    parser.add_argument("--coin", required=True, help="coin ticker or AssetFeed slug, for example BTC or bitcoin")
    args = parser.parse_args(argv)
    try:
        key = os.environ.get("ASSETFEED_API_KEY")
        if not key:
            raise SystemExit("Set ASSETFEED_API_KEY first (https://assetfeed.com/market-data/api?utm_source=github&utm_medium=pr&utm_campaign=integrations&utm_content=ai-trading-agent).")
        try:
            trades = load_trades(args.trades)
        except (OSError, ValueError) as error:
            raise SystemExit(f"Cannot read {args.trades}: {error}")
        if not isinstance(trades, list):
            raise SystemExit("The trade file must hold a list of trades.")
        mentions = fetch(args.coin, "mentions", key)
        mood = fetch(args.coin, "index", key)
        print(render(check(trades, mentions, mood), args.coin))
    except SystemExit as stop:
        print(stop, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
