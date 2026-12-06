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
  miss_*.json            line_statuses pages, all partner lines, status=missing
  any_*.json             line_statuses pages, one line, status=any
  appr_<partnerId>.json  for gsheet partners: get_values result of the approval tab
  active_<partnerId>.json for upload/allowlist partners: the active approval version doc (optional)

OUT_DIR receives: meta.json, part_domains.json, part_conn_<pid>.json,
part_crawl.json, part_appr_<pid>.json, part_status_<pid>.json, digest.json
"""
import argparse, collections, fnmatch, glob, json, os, re, sys


def norm(x):
    x = (x or "").strip().lower()
    x = re.sub(r"^[a-z][a-z0-9+.-]*://", "", x)
    x = x.split("/")[0].split("?")[0].split("#")[0].split(":")[0]
    return x[4:] if x.startswith("www.") else x


def load(p):
    with open(p) as f:
        return json.load(f)


def unwrap(doc):
    """ArtifactData out_dir files may wrap the body as {data: {...}, version: n}."""
    if isinstance(doc, dict) and "data" in doc and isinstance(doc["data"], dict) and "version" in doc:
        return doc["data"]
    return doc


def data_rows(j):
    return j.get("data", j) if isinstance(j, dict) else j


def col_index(letter):
    n = 0
    for ch in letter.strip().upper():
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def canon(raw):
    l = (raw or "").strip().lower()
    if not l:
        return "NS"
    if l.startswith("approv"):
        return "A"
    if l.startswith("pend"):
        return "P"
    if l.startswith("fail"):
        return "F"
    if l in ("not submitted", "not_submitted"):
        return "NS"
    return "R"


def compute_status(d, p, crawl, conn, appr_map):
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
    elif mode == "allowlist":
        ap = "A" if d in appr_map else "NA"
    elif mode == "gsheet_reject":
        ap = "R" if d in appr_map else "NRJ"
    elif mode == "gsheet":
        ap = canon(appr_map[d]) if d in appr_map else "NS"
    elif mode == "statuscode":
        ap = appr_map[d].split("|", 1)[0] if d in appr_map else "NCD"
    else:  # upload: stored as "<code>" or "<code>|<raw text>"
        ap = appr_map[d].split("|", 1)[0] if d in appr_map else "NS"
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
    "OP_ADS": "Missing ads.txt", "OP_APPR": "Missing approval", "OP_CONN": "Missing connection",
    "OP_REJ": "Rejected, high value", "OP_HP": "High potential, 0 imps",
    "OPT_ADS": "No ads.txt, sending requests", "OPT_APPR": "No approval, sending requests",
}


def opportunity(ads, ap, rq, im, net, t):
    """Opportunity / optimization bucket. Mirrors opportunity() in the page."""
    ads_missing = ads in ("N", "NU", "NC")
    ads_ok = ads in ("Y", "YI")
    ap_ok = ap in ("A", "NR", "NRJ", "NCD")
    not_sub = ap in ("NS", "NA")
    rej = ap in ("R", "F")
    if rq <= 0:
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
    if rq >= t["opt"] and ads_missing:
        return "OPT_ADS"
    if rq >= t["opt"] and not ap_ok:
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
    ap.add_argument("--prev", default=None, help="dir holding the previous run's status_<pid>.json docs (for the digest)")
    a = ap.parse_args()
    R, O = a.raw, a.out
    os.makedirs(O, exist_ok=True)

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
    kits = load(os.path.join(R, "kits.json"))
    lines_by_ssp = collections.defaultdict(list)
    for x in kits["lines"]:
        lines_by_ssp[x["ssp"]].append(x["line"])
    for p in partners:
        p["_lines"] = [l for s in p["ssps"] for l in lines_by_ssp.get(s, [])]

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
            sources[f"ovp_{p['id']}"] = {"ok": False, "msg": "report missing"}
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
        sources["ovp_supply"] = {"ok": False, "msg": "supply report missing"}

    # 5. Approvals
    appr_maps, part_appr = {}, {}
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
                        m[norm(r[di])] = (str(r[si]).strip() if len(r) > si else "") or ("Rejected" if mode == "gsheet_reject" else "")  # later rows win
                part_appr[p["id"]] = {"map": m, "rows": len(vals) - 1}
                sources[f"gsheet_{p['id']}"] = {"ok": True}
            else:
                sources[f"gsheet_{p['id']}"] = {"ok": False, "msg": "sheet not read"}
        elif mode in ("upload", "allowlist", "statuscode"):
            f = os.path.join(R, f"active_{p['id']}.json")
            if os.path.exists(f):
                doc = unwrap(load(f))
                m = dict(doc.get("map", {}))
        appr_maps[p["id"]] = m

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
            s = compute_status(d, p, crawl, conns[p["id"]], appr_maps[p["id"]])
            ads, apv, cn, fl = s.split("|")
            net = sum(v for _, v in accts)
            c4 = conns[p["id"]].get(d, (0, 0, 0, 0))
            op = opportunity(ads, apv, c4[0], c4[1], net, thr)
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
    clean_partners = [{k: v for k, v in p.items() if not k.startswith("_")} for p in partners]
    meta = {
        "id": a.run_id,
        "createdAt": a.created_at or __import__("datetime").datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "trigger": a.trigger,
        "window": {"start": a.start, "end": a.end},
        "sources": sources,
        "partners": clean_partners,
        "lines": {s: lines_by_ssp.get(s, []) for p in partners for s in p["ssps"]},
        "sspNames": sorted(lines_by_ssp),
        "networkRevenue": net_rev,
        "domainCount": len(rows),
        "summary": summary,
        "parts": ["domains"] + (["supply"] if part_supply else []) + (["newdoms"] if part_newdoms else []) + (["crawl"] if crawl_ok else []) + [f"status_{p['id']}" for p in partners] + [f"conn_{p['id']}" for p in partners] + [f"appr_{k}" for k in part_appr],
    }

    def dump(name, obj):
        with open(os.path.join(O, name), "w") as f:
            json.dump(obj, f, separators=(",", ":"))

    dump("meta.json", meta)
    dump("part_domains.json", {"rows": rows})
    if part_supply:
        dump("part_supply.json", part_supply)
    if part_newdoms:
        dump("part_newdoms.json", part_newdoms)
    if crawl_ok:
        dump("part_crawl.json", part_crawl)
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
