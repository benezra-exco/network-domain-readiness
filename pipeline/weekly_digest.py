#!/usr/bin/env python3
"""Weekly digest for Network Domain Readiness.

Usage: python3 -I weekly_digest.py LATEST_DIR WEEKAGO_DIR APPROVALS_DIR OUT_MD [IGNORES_DIR]

LATEST_DIR   ArtifactData out_dir dump of runs/<latest>/parts  (+ the run meta saved as meta.json)
WEEKAGO_DIR  dump of runs/<run ~7 days earlier>/parts (status_*.json only needed); may be empty
APPROVALS_DIR files version_<pid>.json = the active approvals/<pid>/versions/<vid> doc
Writes a Markdown digest to OUT_MD and prints a one-line push summary.
"""
import glob, json, os, sys
from datetime import datetime, timezone

OPP = {"OP_ADS": "Add ads.txt line", "OP_APPR": "Submit for approval", "OP_CONN": "Connect", "OP_REJ": "Ask for manual approval", "OP_HP": "Escalate 0 imps", "OPT_ADS": "Remove: no ads.txt", "OPT_APPR": "Remove: not approved", "MG_SETUP": "Fix setup", "MG_ADS": "Fix ads.txt line", "MG_THR": "Escalate throttling", "MG_IVT": "Check traffic quality"}


def load(p):
    with open(p) as f:
        d = json.load(f)
    if isinstance(d, dict) and "data" in d and "version" in d and isinstance(d["data"], dict):
        return d["data"]
    return d


def statuses(folder):
    out = {}
    for f in glob.glob(os.path.join(folder, "**", "status_*.json"), recursive=True):
        out[os.path.basename(f)[7:-5]] = load(f).get("status", {})
    return out


def find(folder, name):
    hits = glob.glob(os.path.join(folder, "**", name), recursive=True)
    return load(hits[0]) if hits else None


def main():
    latest, weekago, apdir, out = sys.argv[1:5]
    meta = find(latest, "meta.json") or {}
    doms = find(latest, "domains.json") or {"rows": []}
    rev = {d: sum(v for _, v in a) for d, a in doms["rows"]}
    acct = {d: " / ".join(k for k, _ in a) for d, a in doms["rows"]}
    cur, old = statuses(latest), statuses(weekago)
    # same default view as the page: hide low-volume domains (Network revenue under $10 and fewer than 2,500 player loads)
    pls = (find(latest, "supply.json") or {}).get("rows")
    low = {d for d in rev if pls is not None and rev[d] < 10 and (pls.get(d) or 0) < 2500}
    names = {p["id"]: p["name"] for p in meta.get("partners", [])}
    w = meta.get("window", {})
    cmp = "Compared with the run 7 days earlier." if old else "No run from a week earlier yet, so every current flag is listed as new."
    md = [f"# Network Domain Readiness: weekly digest", f"Window {w.get('start')} to {w.get('end')} (UTC). {cmp}", ""]
    push = []
    # active ignores (optional 5th arg: dir with the ignores collection dumped by ArtifactData/db_query)
    ign = set()
    if len(sys.argv) > 5 and os.path.isdir(sys.argv[5]):
        now = datetime.now(timezone.utc).isoformat()
        for f in glob.glob(os.path.join(sys.argv[5], "**", "*.json"), recursive=True):
            x = load(f)
            if x.get("status") == "active" and str(x.get("expires", "9")) >= now[:19]:
                ign.add((x.get("domain"), x.get("partner"), x.get("op")))
    def op_of(s):
        f = s.split("|")
        return f[4] if len(f) > 4 else ""
    for pid, st in cur.items():
        pv = old.get(pid, {})
        live = {d: s for d, s in st.items() if d not in low and (d, pid, op_of(s)) not in ign and (d, pid, "ALL") not in ign}
        new_op = sorted([d for d, s in live.items() if op_of(s) and op_of(pv.get(d, "")) != op_of(s)], key=lambda d: -rev.get(d, 0))
        md.append(f"## {names.get(pid, pid)}")
        if old and pid not in old:
            md.append(f"New partner since the last digest: {len(new_op)} open items. See the page.")
            md.append("")
            continue
        md.append(f"**New opportunities and optimization items ({len(new_op)})**" + ("" if new_op else ": none"))
        for d in new_op[:30]:
            md.append(f"- {d} ({acct.get(d, '')}): {OPP.get(op_of(st[d]), op_of(st[d]))}, ${rev.get(d, 0):,.0f} Network revenue")
        conn = sorted([d for d, s in live.items() if op_of(s) == "OP_CONN"], key=lambda d: -rev.get(d, 0))[:10]
        md.append("**Top 10 to connect**" + ("" if conn else ": none"))
        for d in conn:
            md.append(f"- {d} ({acct.get(d, '')}): ${rev.get(d, 0):,.0f}")
        md.append("")
        if new_op:
            push.append(f"{names.get(pid, pid)} +{len(new_op)} items")
    md.append("## Approval files")
    stale = []
    for f in sorted(glob.glob(os.path.join(apdir, "version_*.json"))):
        v = load(f)
        pid = os.path.basename(f)[8:-5]
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(v["uploadedAt"].replace("Z", "+00:00"))).days
        tag = " **(stale, older than 14 days)**" if age > 14 else ""
        if age > 14:
            stale.append(names.get(pid, pid))
        md.append(f"- {names.get(pid, pid)}: {v.get('fileName')} uploaded {v['uploadedAt'][:10]}, {age} days old{tag}")
    if stale:
        push.append("stale approvals: " + ", ".join(stale))
    with open(out, "w") as f:
        f.write("\n".join(md) + "\n")
    print("Weekly readiness digest: " + ("; ".join(push) if push else "no new flags, approval files fresh"))


if __name__ == "__main__":
    main()
