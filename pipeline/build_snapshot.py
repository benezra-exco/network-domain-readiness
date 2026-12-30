#!/usr/bin/env python3
"""Network Domain Readiness - build one run snapshot from raw tool outputs.

Used by the scheduled task (see RUNBOOK.md). The artifact page's "Run now"
does the same thing in JavaScript; both write the same document shapes, and
status logic here mirrors computeStatus() in the page. Keep them in sync.

Usage:
  python3 -I build_snapshot.py RAW_DIR OUT_DIR --run-id ID --start YYYY-MM-DD --end YYYY-MM-DD
                               [--trigger schedule|seed] [--prev PREV_STATUS_JSON]

RAW_DIR must contain (tool results saved as JSON text):
  config.json            the artifact's config/partners doc ({partners:[...]})
  settings.json          optional, config/settings doc ({exclude:[...]})
  domains.json           get_report: domainDetected x accountName, revenue (Network)
  conn_<partnerId>.json  get_report per partner: domainDetected, adRequest/impressions/revenue
  kits.json              crawlex kits("All Kits")
  linetypes_sheet.json   get_values of the "crawlex data" tab (Line, Line type, SSP): which lines are core
  linetypes.json         optional, the artifact's config/linetypes doc, used when the sheet wasn't read
  miss_*.json            line_statuses pages, all partner lines, status=missing
  any_*.json             line_statuses pages, one line, status=any
  appr_<partnerId>.json  for gsheet partners: get_values result of the approval tab
  active_<partnerId>.json for upload/allowlist partners: the active approval version doc (optional)

OUT_DIR receives: meta.json, part_domains.json, part_conn_<pid>.json,
part_crawl.json, part_appr_<pid>.json, part_status_<pid>.json, digest.json,
and linetypes.json (the new config/linetypes doc) when the sheet was read
"""
import argparse, base64, collections, fnmatch, glob, gzip, json, os, re, sys


# Characters that sneak into exported domains: spaces, invisible characters, unreadable bytes, quotes.
JUNK_ENDS = re.compile("^[\\s\\u0000-\\u001f\\u200b-\\u200f\\u2060\\ufeff\\ufffd\"'`]+|[\\s\\u0000-\\u001f\\u200b-\\u200f\\u2060\\ufeff\\ufffd\"'`]+$")
# Looks like a domain: at least one dot, and the last part doesn't start with a digit.
HOST_RE = re.compile(r"^[^\s.@,;]+(\.[^\s.@,;]+)*\.[^\s.@,;\d][^\s.@,;]*$")


def norm(x):
    """Mirrors norm() in the page."""
    x = JUNK_ENDS.sub("", str(x or "")).lower()
    x = re.sub(r"^[a-z][a-z0-9+.-]*://", "", x)
    x = x.split("/")[0].split("?")[0].split("#")[0].split(":")[0]
    x = re.sub(r"^[*.]+|\.+$", "", JUNK_ENDS.sub("", x))
    return x[4:] if x.startswith("www.") else x


MIN_HOST = 0.1  # partner files can be half app IDs (Sovrn), so only a column with almost no domains is a wrong one


def bad_map(m):
    """An approval list whose "domains" are almost all not domains was read from the wrong column. It counts as not read. Mirrors badMap()."""
    return not m or sum(1 for d in m if HOST_RE.match(d)) < len(m) * MIN_HOST


def open_map(doc):
    """An uploaded approval file. Big files are stored compressed next to a Network-only copy. Mirrors openMap() in the page."""
    return json.loads(gzip.decompress(base64.b64decode(doc["gz"]))) if doc.get("gz") else doc


def load(p):
    with open(p) as f:
        return json.load(f)


def unwrap(doc):
    """ArtifactData out_dir files may wrap the body as {data: {...}, version: n}."""
    if isinstance(doc, dict) and "data" in doc and isinstance(doc["data"], dict) and "version" in doc:
        return doc["data"]
    return doc


PART_MAX = 256 * 1024  # one stored record


def pack_crawl(c):
    """The ads.txt data covers every partner's lines, so it is stored packed: the domains once, then one bit per domain for each line.
    Mirrors packCrawl() in the page."""
    miss = c.get("missing") or {}
    doms = sorted(set(c.get("crawled") or []) | set(c.get("invalid") or []) | {d for ds in miss.values() for d in ds})
    pos = {d: i for i, d in enumerate(doms)}

    def bits(ds):
        b = bytearray((len(doms) + 7) // 8)
        for d in ds:
            b[pos[d] >> 3] |= 1 << (pos[d] & 7)
        return base64.b64encode(bytes(b)).decode()
    return {"packed": 1, "domains": doms, "crawled": bits(c.get("crawled") or []), "invalid": bits(c.get("invalid") or []),
            "error": c.get("error") or {}, "missing": {l: bits(ds) for l, ds in miss.items()}}


def unpack_crawl(c):
    """Plain form of a stored ads.txt record. Records saved before the packed form are plain already."""
    if not c or not c.get("packed"):
        return c
    doms = c["domains"]

    def names(s):
        b = base64.b64decode(s or "")
        return [d for i, d in enumerate(doms) if i >> 3 < len(b) and b[i >> 3] >> (i & 7) & 1]
    return {"crawled": names(c.get("crawled")), "invalid": names(c.get("invalid")), "error": c.get("error") or {},
            "missing": {l: names(s) for l, s in (c.get("missing") or {}).items()}}


def data_rows(j):
    return j.get("data", j) if isinstance(j, dict) else j


def col_index(letter):
    n = 0
    for ch in letter.strip().upper():
        n = n * 26 + (ord(ch) - 64)
    return n - 1


CANON_WORD = {"A": "Approved", "R": "Rejected", "P": "Pending", "F": "Failed"}
VAL_KEYS = ("A", "R", "P", "F", "NS")


def val_list(vals, k):
    return [str(x).strip().lower() for x in ((vals or {}).get(k) or []) if str(x).strip()]


def is_skip(raw, vals):
    l = (raw or "").strip().lower()
    return l.startswith("duplicate") or (bool(l) and l in val_list(vals, "skip"))


def canon(raw, vals=None):
    """Mirrors canon() in the page. vals = partner approval.values (exact values per status, set in Settings)."""
    l = (raw or "").strip().lower()
    if vals and l:
        for k in VAL_KEYS:
            if l in val_list(vals, k):
                return k
    if not l:
        return "NS"
    l = re.sub(r"[_\s-]+", " ", l).strip()  # "under_review" reads like "under review"
    if l.startswith("approved") or l == "approve" or l == "live" or l.startswith("ready to go live") or l in ("v", "✓", "✔", "✅", "yes", "y", "ok"):
        return "A"
    if l in ("x", "✗", "✘", "❌", "no", "n"):
        return "R"
    if l.startswith(("pend", "sent for approval", "submitted")) or "in review" in l or "under review" in l or l.startswith(("approval pending", "awaiting", "waiting", "in progress")):
        return "P"
    if l.startswith("fail"):
        return "F"
    if l == "not submitted":
        return "NS"
    return "R"


MG_KNOWN = {"0", "10", "15", "16", "17", "18", "21", "54", "55", "60", "62", "63", "64"}


def code_rules(p):
    a = p.get("approval", {})

    def n(v, d):
        try:
            return float(v)
        except (TypeError, ValueError):
            return d
    return {"setup": n(a.get("pctSetup"), 20), "ads": n(a.get("pctAds"), 20), "url": n(a.get("pctUrl"), 20),
            "bots": n(a.get("pctBots"), 5), "thr": n(a.get("pctThrottle"), 80),
            "rej": {str(c) for c in (a.get("rejectedCodes") or ["21"])}}


def parse_mix(v):
    """'64:92,10:7.5' -> {'64': 92.0, '10': 7.5}"""
    m = {}
    for x in str(v or "").split(","):
        if ":" in x:
            c, pc = x.split(":", 1)
            try:
                m[c] = float(pc)
            except ValueError:
                m[c] = 0.0
    return m or None


def mix_sum(m, *cs):
    return sum(m.get(c, 0) for c in cs)


def code_approval(m, k):
    """Mirrors codeApproval() in the page."""
    if any(m.get(c, 0) > 0 for c in k["rej"]):
        return "R"
    if mix_sum(m, "15", "63") >= k["url"]:
        return "NW"
    top = max(m.items(), key=lambda x: x[1])[0] if m else None
    if top is not None and top not in MG_KNOWN:
        return "RV"
    return "A"


def code_action(ads_ok, ap, net, m, k, t):
    """Status-code action for a sending domain; None = use the normal rules. Mirrors codeAction() in the page."""
    if mix_sum(m, "16") >= k["setup"]:
        return "MG_SETUP"
    if ads_ok and mix_sum(m, "54") >= k["ads"]:
        return "MG_ADS"
    if ap == "NW":
        return "OP_APPR"
    if ap == "R":
        return None
    if mix_sum(m, "17", "18", "62") >= k["bots"]:
        return "MG_IVT"
    if mix_sum(m, "55", "64") >= k["thr"] and net >= t["hp"]:
        return "MG_THR"
    return None


def line_key(ssp, line):
    return str(ssp or "").strip().lower() + "|" + re.sub(r"\s+", "", str(line or "").lower())


def parse_line_types(values):
    """[{k, t}] with t = C (core) or R (rebroadcasting). Mirrors parseLineTypes() in the page."""
    head = [str(x or "").strip().lower() for x in (values or [[]])[0]]
    if not all(c in head for c in ("line", "line type", "ssp")):
        return []
    i_l, i_t, i_s = head.index("line"), head.index("line type"), head.index("ssp")
    rows = []
    for r in values[1:]:
        r = list(r) + [""] * (len(head) - len(r))
        t = str(r[i_t] or "").strip().lower()
        c = "C" if t.startswith("core") else "R" if t.startswith("rebroad") else ""
        if r[i_l] and r[i_s] and c:
            rows.append({"k": line_key(r[i_s], r[i_l]), "t": c})
    return rows if any(x["t"] == "C" for x in rows) else []


def compute_status(d, p, crawl, conn, appr_map, dist=None):
    """Return 'ads|appr|conn|flag' codes. Mirrors the page's computeStatus()."""
    lines = p.get("_lines", [])
    if not lines or not crawl["ok"]:
        ads = "?"
    elif d not in crawl["crawledSet"]:
        ads = "NC"
    elif d in crawl["error"]:
        ads = "NU"
    elif any(d in crawl["missingSets"].get(l, ()) for l in lines):
        ads = "N"
    elif d in crawl["invalidSet"]:
        ads = "YI"
    else:
        ads = "Y"
    mode = p["approval"]["mode"]
    if mode == "not_required":
        ap = "NR"
    elif mode != "statuscode" and bad_map(appr_map):
        ap = "?"  # no readable approval list: unknown, not "Not submitted"
    elif mode == "allowlist":
        ap = "A" if d in appr_map else "NA"
    elif mode == "gsheet_reject":
        ap = "R" if d in appr_map else "NRJ"
    elif mode == "gsheet":
        vals = p["approval"].get("values")
        ap = canon(appr_map[d], vals) if d in appr_map and not is_skip(appr_map[d], vals) else "NS"
    elif mode == "statuscode":
        mix = parse_mix((dist or {}).get(d))
        if mix:
            ap = code_approval(mix, code_rules(p))
        else:
            ap = appr_map[d].split("|", 1)[0] if d in appr_map else "NCD"
    else:  # upload: stored as "<code>" or "<code>|<raw text>"; re-read the raw text with the partner's status values
        if d in appr_map:
            code, _, raw = appr_map[d].partition("|")
            raw = raw or CANON_WORD.get(code, "")
            vals = p["approval"].get("values")
            ap = (canon(raw, vals) if not is_skip(raw, vals) else "NS") if raw else code
        else:
            ap = "NS"
    c = conn.get(d, (0, 0, 0, 0))
    rq, im, rev = c[0], c[1], c[2]
    has_resp = len(c) > 3
    resp = c[3] if has_resp else None
    cn = "L" if im > 0 else ("N" if rq <= 0 else ("R" if not has_resp else ("RS" if resp > 0 else "RQ")))
    ads_ok = ads in ("Y", "YI")
    ap_ok = ap in ("A", "NR", "NRJ", "NCD")
    active = rq > 0 or im > 0
    monetizing = im > 0 or rev > 0
    # Action items (same order and codes as the page's ACTIONS)
    if not active:
        fl = "RNC" if ads_ok and ap_ok else ""
    elif ap == "?":
        fl = ""
    elif ap == "RV":
        fl = "RV"
    elif not ap_ok:
        fl = "KEEP" if monetizing else "DISC"
    elif not ads_ok:
        fl = "ADSFYI" if monetizing else "NOADS"
    elif im == 0:
        fl = "SNI"
    else:
        fl = ""
    return f"{ads}|{ap}|{cn}|{fl}"


ACTIONABLE = ("RNC", "DISC", "NOADS", "SNI", "RV")

OPP_TITLES = {
    "OP_ADS": "Add ads.txt line", "OP_APPR": "Submit for approval", "OP_CONN": "Connect",
    "OP_REJ": "Ask for manual approval", "OP_HP": "Escalate 0 imps",
    "OPT_ADS": "Remove: no ads.txt", "OPT_APPR": "Remove: not approved",
    "MG_SETUP": "Fix setup", "MG_ADS": "Fix ads.txt line", "MG_THR": "Escalate throttling", "MG_IVT": "Check traffic quality",
}


def opportunity(ads, ap, rq, im, net, t, mix=None, rules=None):
    """Opportunity / optimization bucket. Mirrors opportunity() in the page."""
    ads_missing = ads in ("N", "NU", "NC")
    ads_ok = ads in ("Y", "YI")
    if mix and rq > 0:
        a = code_action(ads_ok, ap, net, mix, rules, t)
        if a:
            return a
    ap_ok = ap in ("A", "NR", "NRJ", "NCD")
    not_sub = ap in ("NS", "NA", "NW")
    rej = ap in ("R", "F")
    if rq <= 0:
        if im > 0:
            return ""  # serving, OVP just shows no requests
        if rej:
            return "OP_REJ" if net >= t["rej"] else ""
        if ads_missing and (ap_ok or not_sub):
            return "OP_ADS"
        if ads_ok and not_sub:
            return "OP_APPR"
        if ads_ok and ap_ok:
            return "OP_CONN"
        return ""
    if im > 0:
        return ""
    # Rejected domains never get an ads.txt action: the line wouldn't help.
    if rq >= t["opt"] and ads_missing and not rej:
        return "OPT_ADS"
    if rq >= t["opt"] and not ap_ok and ap != "?":
        return "OPT_APPR"
    if ads_ok and ap_ok and net >= t["hp"]:
        return "OP_HP"
    return ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("raw")
    ap.add_argument("out")
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--trigger", default="schedule")
    ap.add_argument("--created-at", default=None)
    ap.add_argument("--prev", default=None, help="dir holding the previous run's parts (status_<pid>.json for the digest) and meta.json")
    a = ap.parse_args()
    R, O = a.raw, a.out
    os.makedirs(O, exist_ok=True)

    # Backup: a source that fails this run keeps the last good data from the previous run, marked stale with the date it was read.
    def prev_doc(name):
        if not a.prev or not os.path.isdir(a.prev):
            return None
        hits = glob.glob(os.path.join(a.prev, "**", name + ".json"), recursive=True)
        return unwrap(load(hits[0])) if hits else None

    prev_meta = prev_doc("meta") or {}
    stale = {}

    def backup(key, name, msg):
        ps = (prev_meta.get("sources") or {}).get(key) or {}
        if ps.get("ok") is False:
            return None
        doc = prev_doc(name)
        if doc is None:
            return None
        st = ps.get("stale") or {}
        stale[key] = {"from": st.get("from") or ps.get("refreshedAt") or prev_meta.get("createdAt") or "", "run": st.get("run") or prev_meta.get("id") or "", "msg": msg}
        return doc

    cfg = unwrap(load(os.path.join(R, "config.json")))
    partners = cfg["partners"]
    settings = unwrap(load(os.path.join(R, "settings.json"))) if os.path.exists(os.path.join(R, "settings.json")) else {}
    exclude = [x.strip().lower() for x in settings.get("exclude", []) if x.strip()]

    # 1. Domains + accounts
    acc = collections.defaultdict(lambda: collections.defaultdict(float))
    for r in data_rows(load(os.path.join(R, "domains.json"))):
        d = norm(r.get("domainDetected"))
        if d in ("", "-"):
            continue
        acc[d][(r.get("accountName") or "-").strip() or "-"] += r.get("revenue") or 0
    rows = []
    for d, m in acc.items():
        accts = sorted(m.items(), key=lambda kv: -kv[1])
        if len(accts) > 1:
            accts = [x for x in accts if x[0] != "-"] or accts
        rows.append([d, [[k, round(v, 4)] for k, v in accts]])
    rows.sort(key=lambda r: -sum(v for _, v in r[1]))
    domset = {r[0] for r in rows}
    net_rev = round(sum(sum(v for _, v in r[1]) for r in rows), 2)

    # 2. Lines per SSP
    kf = os.path.join(R, "kits.json")
    kits = load(kf) if os.path.exists(kf) else {"lines": []}
    lines_by_ssp = collections.defaultdict(list)
    for x in kits["lines"]:
        lines_by_ssp[x["ssp"]].append(x["line"])
    # SSP names match in any case ("SmartClip ES" in Settings = "Smartclip ES" in CrawlEX). Mirrors kitLines() in the page.
    by_lower = collections.defaultdict(list)
    for s, ls in lines_by_ssp.items():
        by_lower[s.strip().lower()] += ls

    def kit_lines(ssp):
        return by_lower.get(str(ssp).strip().lower(), [])
    run_lines = {s: kit_lines(s) for p in partners for s in p["ssps"]}

    # Core or rebroadcasting, from the "crawlex data" sheet, else the last copy saved in the artifact
    line_types, lt_read = [], False
    sf, cf = os.path.join(R, "linetypes_sheet.json"), os.path.join(R, "linetypes.json")
    if os.path.exists(sf):
        line_types = parse_line_types(load(sf).get("values") or [])
        lt_read = bool(line_types)
    if not line_types and os.path.exists(cf):
        line_types = unwrap(load(cf)).get("rows") or []
    if not line_types:
        print("WARNING: no line types (core / rebroadcasting) read or saved, so every line counts as core", file=sys.stderr)
    rebroadcast = {x["k"] for x in line_types if x["t"] == "R"}

    # 3. Crawl status (network domains only)
    missing = collections.defaultdict(set)
    for f in sorted(glob.glob(os.path.join(R, "miss_*.json"))):
        for r in load(f)["rows"]:
            d = norm(r["domain"])
            if d in domset:
                missing[r["line"]].add(d)
    crawled, error, invalid = set(), {}, set()
    crawl_ok = False
    for f in sorted(glob.glob(os.path.join(R, "any_*.json"))):
        crawl_ok = True
        for r in load(f)["rows"]:
            d = norm(r["domain"])
            if d not in domset:
                continue
            crawled.add(d)
            s = r["status"]
            if s.startswith("Error"):
                error[d] = s[7:][:140]
            elif "Invalid" in s:
                invalid.add(d)
    if not crawl_ok:
        doc = unpack_crawl(backup("crawlex", "crawl", "CrawlEX not read"))
        if doc:
            crawl_ok = True
            crawled, error, invalid = set(doc.get("crawled", [])), dict(doc.get("error", {})), set(doc.get("invalid", []))
            missing = collections.defaultdict(set, {l: set(v) for l, v in (doc.get("missing") or {}).items()})
            # Older crawl data goes with the lines it was read for, so a line it never checked isn't counted as found.
            run_lines = {s: (prev_meta.get("lines") or {}).get(s, []) for s in run_lines}
    for p in partners:
        # Only mandatory (core) lines decide ads.txt Yes / No. A line without a type counts as mandatory. A rebroadcasting line never decides
        # anything, so a partner with only rebroadcasting lines is "not checked".
        p["_lines"] = [l for s in p["ssps"] for l in run_lines[s] if line_key(s, l) not in rebroadcast]
        if not p["_lines"] and any(run_lines[s] for s in p["ssps"]):
            print(f"WARNING: {p['name']}: every line is typed rebroadcasting, so its ads.txt isn't checked", file=sys.stderr)
    crawl = {"ok": crawl_ok, "crawledSet": crawled, "error": error, "invalidSet": invalid, "missingSets": missing}
    part_crawl = {
        "crawled": sorted(crawled),
        "error": error,
        "invalid": sorted(invalid),
        "missing": {l: sorted(v) for l, v in missing.items()},
    }

    # 4. Connection per partner
    conns, part_conn, sources = {}, {}, {}
    for p in partners:
        f = os.path.join(R, f"conn_{p['id']}.json")
        c = collections.defaultdict(lambda: [0, 0, 0.0, 0])
        if os.path.exists(f):
            for r in data_rows(load(f)):
                d = norm(r.get("domainDetected"))
                if d not in domset:
                    continue
                c[d][0] += r.get("adRequest") or 0
                c[d][1] += r.get("impressions") or 0
                c[d][2] += r.get("revenue") or 0
                c[d][3] += r.get("adResponse") or 0
            sources[f"ovp_{p['id']}"] = {"ok": True}
        else:
            doc = backup(f"ovp_{p['id']}", f"conn_{p['id']}", "report missing")
            for d, v in ((doc or {}).get("rows") or {}).items():
                if d in domset:
                    c[d] = (list(v) + [0, 0, 0, 0])[:4]
            sources[f"ovp_{p['id']}"] = {"ok": True} if doc else {"ok": False, "msg": "report missing"}
        conns[p["id"]] = c
        part_conn[p["id"]] = {d: [v[0], v[1], round(v[2], 4), v[3]] for d, v in c.items()}

    # Player loads per detected domain (OVP supply report), for volume context and the low-volume filter
    part_supply = None
    f = os.path.join(R, "supply.json")
    if os.path.exists(f):
        pl = collections.Counter()
        for r in data_rows(load(f)):
            d = norm(r.get("domainDetected"))
            if d in domset:
                pl[d] += r.get("playerLoad") or 0
        part_supply = {"rows": dict(pl)}
        sources["ovp_supply"] = {"ok": True}
    else:
        doc = backup("ovp_supply", "supply", "supply report missing")
        if doc:
            part_supply = {"rows": {d: v for d, v in (doc.get("rows") or {}).items() if d in domset}}
        sources["ovp_supply"] = {"ok": True} if doc else {"ok": False, "msg": "supply report missing"}

    # 5. Approvals
    appr_maps, part_appr, dists = {}, {}, {}
    for p in partners:
        mode = p["approval"]["mode"]
        m = {}
        if mode in ("gsheet", "gsheet_reject"):
            f = os.path.join(R, f"appr_{p['id']}.json")
            if os.path.exists(f):
                vals = load(f)["values"]
                di, si = col_index(p["approval"].get("domainCol", "D")), col_index(p["approval"].get("statusCol", "H"))
                for r in vals[1:]:
                    if len(r) > di and str(r[di]).strip():
                        d = norm(r[di])
                        v = (str(r[si]).strip() if len(r) > si else "") or ("Rejected" if mode == "gsheet_reject" else "")
                        sv = p["approval"].get("values")
                        if d in m and (not v or is_skip(v, sv)):
                            continue  # later rows win, unless they add nothing
                        m[d] = "" if is_skip(v, sv) else v
                part_appr[p["id"]] = {"map": m, "rows": len(vals) - 1}
                sources[f"gsheet_{p['id']}"] = {"ok": True}
            else:
                doc = backup(f"gsheet_{p['id']}", f"appr_{p['id']}", "sheet not read")
                if doc:
                    m = dict(doc.get("map") or {})
                    part_appr[p["id"]] = doc
                sources[f"gsheet_{p['id']}"] = {"ok": True} if doc else {"ok": False, "msg": "sheet not read"}
        elif mode in ("upload", "allowlist", "statuscode"):
            # Partners split by demand type can share one uploaded file (approval.sameAs). Mirrors upId() in the page.
            f = os.path.join(R, f"active_{p['approval'].get('sameAs') or p['id']}.json")
            if os.path.exists(f):
                doc = open_map(unwrap(load(f)))
                m = dict(doc.get("map", {}))
                if mode == "statuscode":
                    dists[p["id"]] = doc.get("dist") or {}
        appr_maps[p["id"]] = m
        if m and bad_map(m):
            print(f"WARNING {p['name']}: the approval source has no domains in the chosen column, so its approvals show as Not checked")

    # 5b. New domains: Network requests in the last 30 days and none in the 30 days before
    part_newdoms = None
    if os.path.exists(os.path.join(R, "new_last30.json")) and os.path.exists(os.path.join(R, "new_prev30.json")):
        seen = {norm(r.get("domainDetected")) for r in data_rows(load(os.path.join(R, "new_prev30.json"))) if (r.get("adRequest") or 0) > 0}
        agg = {}
        for r in data_rows(load(os.path.join(R, "new_last30.json"))):
            d = norm(r.get("domainDetected"))
            if d in ("", "-") or d in seen:
                continue
            o = agg.setdefault(d, {"req": 0, "rev": 0.0, "acc": collections.Counter()})
            o["req"] += r.get("adRequest") or 0
            o["rev"] += r.get("revenue") or 0
            o["acc"][(r.get("accountName") or "-").strip() or "-"] += r.get("revenue") or 0
        first = {}
        for f in sorted(glob.glob(os.path.join(R, "new_dates_*.json"))):
            for r in data_rows(load(f)):
                if (r.get("adRequest") or 0) > 0:
                    d = norm(r.get("domainDetected"))
                    if d not in first or r["date"] < first[d]:
                        first[d] = r["date"]
        nw = settings.get("_newWindow") or {}
        part_newdoms = {"window": nw.get("window", {}), "prevWindow": nw.get("prevWindow", {}),
                        "rows": sorted([[d, o["req"], round(o["rev"], 2), [[k, round(v, 2)] for k, v in o["acc"].most_common()], first.get(d, "")]
                                        for d, o in agg.items() if o["req"] > 0], key=lambda x: -x[2])}
        sources["ovp_new"] = {"ok": True}
    else:
        part_newdoms = backup("ovp_new", "newdoms", "new domains report missing")
        sources["ovp_new"] = {"ok": True} if part_newdoms else {"ok": False, "msg": "new domains report missing"}

    # 6. Status per partner per domain
    def excluded(d):
        return any(fnmatch.fnmatch(d, pat) for pat in exclude)

    thr = {"rej": float(settings.get("rejectHigh") or 1000), "hp": float(settings.get("highPotential") or 500), "opt": float(settings.get("optMinRequests") or 20000)}
    low_rev = float(settings.get("lowRevenue") or 10)
    low_pl = float(settings.get("lowPlayerLoads") or 2500)
    status, summary = {}, {}
    for p in partners:
        st = {}
        cnt = collections.Counter()
        rev = 0.0
        for d, accts in rows:
            if excluded(d):
                continue
            dist = dists.get(p["id"])
            s = compute_status(d, p, crawl, conns[p["id"]], appr_maps[p["id"]], dist)
            ads, apv, cn, fl = s.split("|")
            net = sum(v for _, v in accts)
            c4 = conns[p["id"]].get(d, (0, 0, 0, 0))
            op = opportunity(ads, apv, c4[0], c4[1], net, thr, parse_mix(dist.get(d)) if dist else None, code_rules(p))
            st[d] = s + "|" + op
            pl = part_supply["rows"].get(d, 0) if part_supply else None
            low = part_supply is not None and net < low_rev and pl < low_pl
            if not low:  # same default view as the page (low-volume domains hidden)
                cnt["live"] += 1
                if c4[0] > 0:
                    cnt["present"] += 1
                if op:
                    cnt["op_" + op] += 1
            cnt["domains"] += 1
            cnt["ads_" + ads] += 1
            cnt["ap_" + apv] += 1
            cnt["cn_" + cn] += 1
            if fl:
                cnt["fl_" + fl] += 1
            rev += conns[p["id"]].get(d, (0, 0, 0))[2]
        status[p["id"]] = st
        send_ads = sum(conns[p["id"]].get(d, (0, 0, 0))[2] for d, s in st.items() if s.split("|")[0] not in ("Y", "YI", "?") and s.split("|")[2] != "N")
        summary[p["id"]] = dict(cnt, partnerRevenue=round(rev, 2), sendAdsRev=round(send_ads, 2))

    sources["crawlex"] = {"ok": crawl_ok}
    for k, v in stale.items():
        sources[k] = {"ok": True, "stale": v}
    clean_partners = [{k: v for k, v in p.items() if not k.startswith("_")} for p in partners]
    meta = {
        "id": a.run_id,
        "createdAt": a.created_at or __import__("datetime").datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "trigger": a.trigger,
        "window": {"start": a.start, "end": a.end},
        "sources": sources,
        "partners": clean_partners,
        "lines": run_lines,
        "sspNames": sorted(lines_by_ssp),
        "networkRevenue": net_rev,
        "domainCount": len(rows),
        "summary": summary,
        "parts": ["domains"] + (["supply"] if part_supply else []) + (["newdoms"] if part_newdoms else []) + (["crawl"] if crawl_ok else []) + [f"status_{p['id']}" for p in partners] + [f"conn_{p['id']}" for p in partners] + [f"appr_{k}" for k in part_appr],
    }

    def dump(name, obj):
        with open(os.path.join(O, name), "w") as f:
            json.dump(obj, f, separators=(",", ":"))
        size = os.path.getsize(os.path.join(O, name))
        if size > PART_MAX and name != "digest.json":
            print(f"WARNING: {name} is {size // 1024} KB, over the 256 KB a record can hold. Storage will refuse it.", file=sys.stderr)

    dump("meta.json", meta)
    if lt_read:
        dump("linetypes.json", {"rows": line_types, "readAt": meta["createdAt"]})
    dump("part_domains.json", {"rows": rows})
    if part_supply:
        dump("part_supply.json", part_supply)
    if part_newdoms:
        dump("part_newdoms.json", part_newdoms)
    if crawl_ok:
        dump("part_crawl.json", pack_crawl(part_crawl))
    for pid, st in status.items():
        dump(f"part_status_{pid}.json", {"status": st})
    for pid, c in part_conn.items():
        dump(f"part_conn_{pid}.json", {"rows": c})
    for pid, m in part_appr.items():
        dump(f"part_appr_{pid}.json", m)

    # 7. Digest material (used by the weekly/daily tasks)
    top_rev = {r[0]: sum(v for _, v in r[1]) for r in rows}
    acct = {r[0]: " / ".join(k for k, _ in r[1]) for r in rows}
    prev = {}
    if a.prev and os.path.isdir(a.prev):
        for f in glob.glob(os.path.join(a.prev, "status_*.json")):
            doc = unwrap(load(f))
            prev[os.path.basename(f)[7:-5]] = doc.get("status", {})
    top50 = [r[0] for r in rows[:50]]
    digest = {"window": meta["window"], "partners": {}}
    for p in partners:
        st, pv = status[p["id"]], prev.get(p["id"], {})
        def op_of(x):
            f = x.split("|")
            return f[4] if len(f) > 4 else ""
        new_send = [d for d, s in st.items() if op_of(s) and op_of(pv.get(d, "")) != op_of(s)]
        rnc = sorted([d for d, s in st.items() if s.split("|")[3] == "RNC"], key=lambda d: -top_rev[d])[:10]
        lost = [d for d in top50 if d in st and d in pv and pv[d].split("|")[0] in ("Y", "YI") and st[d].split("|")[0] not in ("Y", "YI")]
        send_ads_rev = round(sum(conns[p["id"]].get(d, (0, 0, 0))[2] for d, s in st.items() if s.split("|")[0] not in ("Y", "YI", "?") and s.split("|")[2] != "N"), 2)
        digest["partners"][p["id"]] = {
            "name": p["name"],
            "newSending": [{"domain": d, "account": acct[d], "opportunity": OPP_TITLES.get(op_of(st[d]), op_of(st[d]))} for d in new_send],
            "readyNotConnectedTop10": [{"domain": d, "account": acct[d], "networkRevenue": round(top_rev[d], 2)} for d in rnc],
            "top50LostLine": lost,
            "sendingWithoutAdsTxtPartnerRevenue": send_ads_rev,
            "summary": summary[p["id"]],
        }
    dump("digest.json", digest)
    print(json.dumps({"runId": a.run_id, "domains": len(rows), "networkRevenue": net_rev,
                      "summary": {k: {x: v[x] for x in ("live", "present", "op_OP_ADS", "op_OP_APPR", "op_OP_CONN", "op_OP_REJ", "op_OP_HP", "op_OPT_ADS", "op_OPT_APPR", "partnerRevenue") if x in v} for k, v in summary.items()}}, indent=1))


if __name__ == "__main__":
    main()
