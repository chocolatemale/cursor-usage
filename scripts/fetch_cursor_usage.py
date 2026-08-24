#!/usr/bin/env python3
"""Fetch this Cursor account's current-cycle usage. Never prints the session token.

Writes /tmp/cursor-usage/report.json (sanitized). Stdout is numbers and paths only.

Usage:
  python3 fetch_cursor_usage.py
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
import re
import sqlite3
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

BASE = "https://cursor.com"
OUT = Path("/tmp/cursor-usage")
PAGE_SIZE = 1000
MAX_PAGES = 40
LOCAL_TZ = dt.datetime.now().astimezone().tzinfo or dt.timezone.utc

AUTO_PREFIXES = (
    "cursor-grok",
    "grok-",
    "composer",
    "vega",
    "default",
    "sand-",
)
API_PREFIXES = ("claude", "gpt", "gemini", "o1", "o3", "o4")


def jwt_claims(tok: str) -> dict:
    try:
        p = tok.split(".")[1]
        p += "=" * (-len(p) % 4)
        return json.loads(base64.urlsafe_b64decode(p))
    except Exception:
        return {}


def from_keychain() -> str | None:
    if sys.platform != "darwin":
        return None
    try:
        out = subprocess.run(
            ["security", "find-generic-password", "-s", "cursor-access-token", "-w"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        return out.stdout.strip() or None
    except Exception:
        return None


def from_state_db() -> str | None:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path.home() / ".config"
    for app in ("Cursor", "Cursor Nightly"):
        path = base / app / "User" / "globalStorage" / "state.vscdb"
        if not path.exists():
            continue
        try:
            con = sqlite3.connect("file:%s?mode=ro" % path, uri=True)
            try:
                row = con.execute(
                    "SELECT value FROM ItemTable WHERE key = ?",
                    ("cursorAuth/accessToken",),
                ).fetchone()
            finally:
                con.close()
        except Exception:
            continue
        if row and row[0]:
            v = row[0]
            if isinstance(v, bytes):
                v = v.decode("utf-8", "ignore")
            return v.strip().strip('"')
    return None


def resolve_cookie():
    for name, src in (
        ("$CURSOR_SESSION_TOKEN", lambda: os.environ.get("CURSOR_SESSION_TOKEN")),
        ("macOS Keychain", from_keychain),
        ("Cursor state.vscdb", from_state_db),
    ):
        try:
            tok = src()
        except Exception:
            continue
        if not tok:
            continue
        tok = tok.strip().replace("%3A%3A", "::")
        if "::" in tok:
            return tok, name
        claims = jwt_claims(tok)
        sub = claims.get("sub")
        if not sub or claims.get("type") == "api_key_token":
            continue
        return "%s::%s" % (sub.split("|")[-1], tok), name
    return None, None


def request(cookie, path, method="GET", body=None):
    headers = {
        "Cookie": "WorkosCursorSessionToken=" + cookie.replace("::", "%3A%3A"),
        "Accept": "application/json",
        "User-Agent": "cursor-usage-skill/1.0",
    }
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
        headers["Origin"] = BASE
    urllib_request = __import__("urllib.request", fromlist=["Request", "urlopen"])
    urllib_error = __import__("urllib.error", fromlist=["HTTPError"])
    req = urllib_request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib_request.urlopen(req, timeout=60) as r:
            raw = r.read().decode("utf-8", "ignore")
    except urllib_error.HTTPError as e:
        return {"__error__": e.code, "__body__": e.read().decode("utf-8", "ignore")[:400]}
    except Exception as e:
        return {"__error__": "network", "__body__": type(e).__name__}
    return json.loads(raw) if raw else {}


def event_cents(e: dict) -> float:
    if e.get("chargedCents") not in (None, "", "-"):
        try:
            return float(e["chargedCents"])
        except Exception:
            pass
    tu = e.get("tokenUsage") or {}
    if tu.get("totalCents") is not None:
        try:
            return float(tu["totalCents"])
        except Exception:
            pass
    return 0.0


def event_tokens(e: dict) -> dict:
    tu = e.get("tokenUsage") or {}
    return {
        "input": int(tu.get("inputTokens") or 0),
        "output": int(tu.get("outputTokens") or 0),
        "cache_write": int(tu.get("cacheWriteTokens") or 0),
        "cache_read": int(tu.get("cacheReadTokens") or 0),
    }


def pool_of(model: str) -> str:
    m = (model or "").lower()
    if any(m.startswith(p) for p in AUTO_PREFIXES):
        return "auto"
    if any(m.startswith(p) for p in API_PREFIXES):
        return "api"
    return "other"


def fmt_jst(ms: int | None) -> str | None:
    if not ms:
        return None
    return dt.datetime.fromtimestamp(ms / 1000, tz=LOCAL_TZ).strftime("%Y-%m-%d %H:%M")


def extract_title(path: Path) -> str | None:
    try:
        with path.open() as f:
            for line in f:
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if obj.get("role") != "user":
                    continue
                msg = obj.get("message") or obj
                content = msg.get("content") if isinstance(msg, dict) else None
                if isinstance(content, str) and content.strip():
                    return " ".join(content.split())[:140]
                if isinstance(content, list):
                    for part in content:
                        if isinstance(part, dict) and part.get("type") == "text":
                            t = (part.get("text") or "").strip()
                            if t:
                                return " ".join(t.split())[:140]
    except Exception:
        return None
    return None


def load_transcript_titles() -> tuple[dict, dict]:
    titles: dict = {}
    child_to_parent: dict = {}
    root = Path.home() / ".cursor" / "projects"
    if not root.exists():
        return titles, child_to_parent
    for tf in root.rglob("*.jsonl"):
        if "agent-transcripts" not in tf.parts:
            continue
        parts = tf.parts
        i = parts.index("agent-transcripts")
        project = parts[i - 1] if i > 0 else ""
        parent_id = parts[i + 1] if i + 1 < len(parts) else tf.stem
        is_sub = "subagents" in parts
        cid = tf.stem
        title = extract_title(tf)
        titles[cid] = {
            "title": title or cid[:8],
            "project": project,
            "source": "transcript",
            "parent_id": parent_id if is_sub else cid,
        }
        if is_sub:
            child_to_parent[cid] = parent_id
    return titles, child_to_parent


def load_grok_titles() -> dict:
    out = {}
    p = Path.home() / "Library/Application Support/Grok Bot/sand-client-persistence"
    if not p.exists():
        return out
    for f in p.glob("*.blob"):
        try:
            data = json.loads(f.read_text())
        except Exception:
            continue
        val = data.get("value")
        rows = val.get("rows") if isinstance(val, dict) else None
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            aid = row.get("id")
            name = row.get("name") or row.get("title")
            if isinstance(aid, str) and isinstance(name, str) and name.strip():
                out[aid] = {
                    "title": name.strip()[:140],
                    "source": "grok-bot",
                    "project": "Grok Bot",
                }
    return out


def load_cloud_titles() -> dict:
    out = {}
    if sys.platform == "darwin":
        db = (
            Path.home()
            / "Library/Application Support/Cursor/User/globalStorage/state.vscdb"
        )
    else:
        return out
    if not db.exists():
        return out
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db, uri=True)
        rows = con.execute(
            "SELECT key, value FROM ItemTable WHERE key LIKE 'cloudAgentRepository.agents%'"
        ).fetchall()
        con.close()
    except Exception:
        return out
    for _key, value in rows:
        if isinstance(value, bytes):
            value = value.decode("utf-8", "ignore")
        try:
            agents = json.loads(value)
        except Exception:
            continue
        if not isinstance(agents, list):
            continue
        for a in agents:
            if not isinstance(a, dict):
                continue
            aid = a.get("bcId") or a.get("id")
            name = a.get("name")
            if isinstance(aid, str) and isinstance(name, str) and name.strip():
                out[aid] = {
                    "title": name.strip()[:140],
                    "source": "cloud-agent",
                    "project": "Cloud Agent",
                }
    return out


def product_of(cid: str, bucket: dict, grok: dict, cloud: dict) -> str:
    if bucket.get("cloud_agent") or cid in cloud:
        return "cloud"
    if cid in grok or any(r in grok for r in bucket["raw_ids"]):
        return "grok"
    return "ide"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    cookie, src = resolve_cookie()
    if not cookie:
        print("NO_SESSION")
        return 1

    me = request(cookie, "/api/auth/me")
    if me.get("__error__"):
        print("auth_me_error", me.get("__error__"))
        return 1
    print("auth_ok", src)

    summary = request(cookie, "/api/usage-summary")
    period = request(cookie, "/api/dashboard/get-current-period-usage", "POST", {})
    plan_info = request(cookie, "/api/dashboard/get-plan-info", "POST", {})
    hard = request(cookie, "/api/dashboard/get-hard-limit", "POST", {})
    sand = request(cookie, "/api/dashboard/get-sand-usage-status", "POST", {})

    plan = ((summary.get("individualUsage") or {}).get("plan") or {})
    on_demand = ((summary.get("individualUsage") or {}).get("onDemand") or {})
    start_iso = summary.get("billingCycleStart")
    end_iso = summary.get("billingCycleEnd")

    now = dt.datetime.now(dt.timezone.utc)
    try:
        cycle_start = dt.datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
    except Exception:
        cycle_start = now - dt.timedelta(days=30)
    start_ms = int(cycle_start.timestamp() * 1000)
    end_ms = int(now.timestamp() * 1000)

    aggregated = request(
        cookie,
        "/api/dashboard/get-aggregated-usage-events",
        "POST",
        {"startDate": start_ms, "endDate": end_ms},
    )

    events, page, total = [], 1, None
    while page <= MAX_PAGES:
        chunk = request(
            cookie,
            "/api/dashboard/get-filtered-usage-events",
            "POST",
            {
                "startDate": start_ms,
                "endDate": end_ms,
                "page": page,
                "pageSize": PAGE_SIZE,
            },
        )
        if chunk.get("__error__"):
            print("events_error_page", page, chunk.get("__error__"))
            break
        if total is None:
            total = int(chunk.get("totalUsageEventsCount") or 0)
        rows = chunk.get("usageEventsDisplay") or []
        events.extend(rows)
        print("page", page, "+", len(rows), "have", len(events), "/", total)
        if not rows or (total is not None and len(events) >= total):
            break
        page += 1

    titles, child_to_parent = load_transcript_titles()
    grok = load_grok_titles()
    cloud = load_cloud_titles()
    titles.update(grok)
    titles.update(cloud)

    by_conv = defaultdict(
        lambda: {
            "n": 0,
            "cents": 0.0,
            "tokens": 0,
            "models": defaultdict(lambda: {"n": 0, "cents": 0.0}),
            "first": None,
            "last": None,
            "raw_ids": set(),
            "cloud_agent": None,
        }
    )
    by_model = defaultdict(lambda: {"n": 0, "cents": 0.0, "pool": "other"})
    by_product = defaultdict(float)
    pool_cents = defaultdict(float)

    for e in events:
        cid = e.get("conversationId") or e.get("cloudAgentId") or "unknown"
        if cid in ("null", "", None):
            cid = e.get("cloudAgentId") or "unknown"
        parent = child_to_parent.get(cid, cid)
        b = by_conv[parent]
        b["raw_ids"].add(cid)
        cents = event_cents(e)
        tok = event_tokens(e)
        tok_all = sum(tok.values())
        model = e.get("model") or "?"
        pool = pool_of(model)
        b["n"] += 1
        b["cents"] += cents
        b["tokens"] += tok_all
        b["models"][model]["n"] += 1
        b["models"][model]["cents"] += cents
        if e.get("cloudAgentId") not in (None, "", "null"):
            b["cloud_agent"] = e["cloudAgentId"]
        ts = None
        try:
            ts = int(e.get("timestamp"))
        except Exception:
            pass
        if ts:
            b["first"] = ts if b["first"] is None else min(b["first"], ts)
            b["last"] = ts if b["last"] is None else max(b["last"], ts)
        by_model[model]["n"] += 1
        by_model[model]["cents"] += cents
        by_model[model]["pool"] = pool
        pool_cents[pool] += cents

    tasks = []
    for cid, b in by_conv.items():
        meta = titles.get(cid) or {}
        title = meta.get("title")
        if not title or title.startswith(cid[:8]):
            for rid in b["raw_ids"]:
                t2 = (titles.get(rid) or {}).get("title")
                if t2 and not t2.startswith(rid[:8]):
                    title = t2
                    meta = titles[rid]
                    break
        if not title:
            title = "Untitled chat %s" % cid[:8]
        product = product_of(cid, b, grok, cloud)
        by_product[product] += b["cents"]
        where = {
            "ide": "Cursor IDE",
            "grok": "Grok Bot",
            "cloud": "Cloud Agent",
        }[product]
        if meta.get("project") and product == "ide":
            project = re.sub(r"^Users-[^-]+-", "", meta["project"])
            where = "Cursor · %s" % project
        tasks.append(
            {
                "id": cid,
                "name": title,
                "where": where,
                "product": product,
                "usd": round(b["cents"] / 100.0, 2),
                "events": b["n"],
                "tokensM": round(b["tokens"] / 1e6, 1),
                "when": (fmt_jst(b["first"]) or "")[:10],
                "byModel": {
                    m: round(d["cents"] / 100.0, 2)
                    for m, d in sorted(b["models"].items(), key=lambda kv: -kv[1]["cents"])
                    if d["cents"] > 0
                },
            }
        )
    tasks.sort(key=lambda x: -x["usd"])

    ts_all = []
    for e in events:
        try:
            ts_all.append(int(e["timestamp"]))
        except Exception:
            pass

    def pct(x):
        try:
            return float(x)
        except Exception:
            return None

    total_pct = pct(plan.get("totalPercentUsed"))
    auto_pct = pct(plan.get("autoPercentUsed"))
    api_pct = pct(plan.get("apiPercentUsed"))
    list_usd = sum(t["usd"] for t in tasks)
    auto_usd = round(pool_cents["auto"] / 100.0, 2)
    api_usd = round(pool_cents["api"] / 100.0, 2)

    pu = period.get("planUsage") or {}
    days_left = None
    try:
        end = dt.datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
        days_left = (end - now).total_seconds() / 86400.0
    except Exception:
        pass

    report = {
        "auth_source": src,
        "cycle": {
            "start": start_iso,
            "end": end_iso,
            "membership": summary.get("membershipType"),
            "days_left": days_left,
        },
        "quota": {
            "totalPercentUsed": total_pct,
            "autoPercentUsed": auto_pct,
            "apiPercentUsed": api_pct,
            "total_left_pct": None if total_pct is None else 100 - total_pct,
            "auto_left_pct": None if auto_pct is None else 100 - auto_pct,
            "api_left_pct": None if api_pct is None else 100 - api_pct,
        },
        "included_cents": {
            "used": plan.get("used"),
            "limit": plan.get("limit"),
            "remaining": plan.get("remaining"),
            "breakdown": plan.get("breakdown"),
            "totalSpend": pu.get("totalSpend"),
            "displayMessage": period.get("displayMessage"),
            "includedAmountCents": ((plan_info.get("planInfo") or {}).get("includedAmountCents")),
            "price": ((plan_info.get("planInfo") or {}).get("price")),
        },
        "on_demand": on_demand,
        "hard_limit": hard,
        "sand": {
            "usagePercent": sand.get("usagePercent"),
            "nextResetTimestampUtc": sand.get("nextResetTimestampUtc"),
            "grokPlanLabel": sand.get("grokPlanLabel"),
        }
        if isinstance(sand, dict) and not sand.get("__error__")
        else sand,
        "list_price": {
            "usd": round(list_usd, 2),
            "auto_usd": auto_usd,
            "api_usd": api_usd,
            "other_usd": round(pool_cents["other"] / 100.0, 2),
            "by_product": {k: round(v / 100.0, 2) for k, v in by_product.items()},
            "event_count": len(events),
            "event_total_reported": total,
            "conversation_count": len(tasks),
            "window_jst": {
                "start": fmt_jst(min(ts_all) if ts_all else None),
                "end": fmt_jst(max(ts_all) if ts_all else None),
            },
        },
        "by_model": [
            {
                "model": m,
                "pool": d["pool"],
                "usd": round(d["cents"] / 100.0, 2),
                "events": d["n"],
            }
            for m, d in sorted(by_model.items(), key=lambda kv: -kv[1]["cents"])
        ],
        "top_tasks": tasks[:20],
        "aggregated_error": aggregated.get("__error__") if isinstance(aggregated, dict) else None,
    }

    (OUT / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
    print(
        "quota total/auto/api",
        total_pct,
        auto_pct,
        api_pct,
    )
    print("list_price", report["list_price"]["usd"], "auto", auto_usd, "api", api_usd)
    print("events", len(events), "tasks", len(tasks))
    print("wrote", OUT / "report.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
