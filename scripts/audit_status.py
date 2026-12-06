#!/usr/bin/env python3
"""audit_status.py — post-publish audit plumbing (order item 6).

Parses audit_nightly.py output and records the result in status.json:
  * CRITICAL → served files under --restore-dir are restored to the last good
    commit (a rejected publish writes nothing), status.json names the failing
    checks in failure_reason, exit 1 (the workflow step fails; the deploy then
    publishes the last good board + the new status.json so the dashboard
    shows the rejection — the [8.2] semantics).
  * HIGH → logged in status.json.audit.high; surfaced in the dashboard status
    strip; never blocks.

usage: audit_status.py <audit_report.txt> --status <status.json> --restore-dir <dir>
"""
import json, re, subprocess, sys
from datetime import datetime
from pathlib import Path

LINE = re.compile(r"^\[(CRITICAL|HIGH|MEDIUM|INFO)\s*\]\s+(\S+)\s+(.*)$")
PRESERVE_NEW = Path("analyst") / "snapshots"                   # relative to --restore-dir (6-Dec-2026)
KEEP_NAME = re.compile(r"^20\d\d-\d\d-\d\d\.json$")         # the session files, never _index.json


def main() -> int:
    args = sys.argv[1:]
    report = Path(args[0])
    status = Path(args[args.index("--status") + 1]) if "--status" in args else Path("data/status.json")
    restore = Path(args[args.index("--restore-dir") + 1]) if "--restore-dir" in args else Path("data")
    repo = status.resolve().parent.parent if status.resolve().parent.name == "data" else Path.cwd()

    # Order 9-Sept, B3: each repository's deploy is blocked only by CRITICAL
    # findings whose label belongs to that repository. Cross-file findings
    # (xfile:*) are reported in both status strips and block neither.
    # Order 16-Sept 6.4: one repository, one deploy — every CRITICAL blocks (--scope all, the default).
    # The per-repository scopes remain only for a manual run against a split tree.
    scope = args[args.index("--scope") + 1] if "--scope" in args else "all"

    def scope_of(check: str) -> str:
        if check.startswith("xfile:"):
            return "xfile"
        if check.startswith("screener:") or check in ("governance:visibility", "governance:review_overdue"):
            return "screener"
        return "tournament"

    findings = []
    text = report.read_text(encoding="utf-8", errors="replace")
    for ln in text.splitlines():
        m = LINE.match(ln.strip())
        if m:
            findings.append((m.group(1), m.group(2), m.group(3)))
    # F1 (7-Oct-2026): the referee fails closed. On 6 Oct audit_nightly.py crashed, its report held a traceback and
    # no finding lines, and this step recorded 0 findings and let the publish through. A report without the
    # referee's final "REFEREE COMPLETE" line, or with a traceback in it, is CRITICAL referee:crashed and is
    # treated like any other CRITICAL: served files restored, failure_reason written, exit 1.
    complete = re.search(r"^REFEREE COMPLETE: (\d+) findings; (\d+) CRITICAL\s*$", text, re.M)
    # G6 (7-Oct-2026, second follow-up): a finding's message may quote an error text that contains the word
    # "Traceback" (the options check quotes the step's annotation); only a line that BEGINS a Python traceback and is
    # not a finding line marks a crash
    tb_line = any(ln.startswith("Traceback (most recent call last):") and not LINE.match(ln.strip()) for ln in text.splitlines())
    if complete is None or tb_line:
        why = ("a traceback is in the report" if tb_line else "no REFEREE COMPLETE line") + \
              ("" if complete else "; the referee did not finish")
        findings.append(("CRITICAL", "referee:crashed", f"the referee did not complete ({why}); nothing it reported can be trusted"))
    elif int(complete.group(1)) != len(findings):
        findings.append(("CRITICAL", "referee:crashed", f"the referee reported {complete.group(1)} findings but {len(findings)} lines were parsed"))
    crit_all = sorted({c for s, c, _ in findings if s == "CRITICAL"})
    crit = sorted(crit_all) if scope == "all" else sorted({c for c in crit_all if scope_of(c) == scope})   # blocking here
    crit_other = [] if scope == "all" else sorted({c for c in crit_all if scope_of(c) not in (scope, "xfile")})
    high = sorted({c for s, c, _ in findings if s == "HIGH"})
    xfile = sorted({f"{s}:{c}" for s, c, _ in findings if scope_of(c) == "xfile" and s in ("CRITICAL", "HIGH")})
    block = {
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "scope": scope,
        "n_findings": len(findings),
        "critical": crit,                 # blocking for THIS repository
        "critical_other_repo": crit_other, # reported, does not block here
        "xfile": xfile,                   # reported in both strips, blocks neither
        "high": high,
        "report": str(report),
    }

    if crit:
        # Served files back to the last good commit; ONLY status.json changes — and, from 6-Dec-2026, the session's
        # NEW analyst snapshot file. That file is a write-once capture of the provider's estimates at that moment (one
        # writer per session, immutable, never served as a computed figure); it cannot be taken again later, and the
        # restore deleted it on the blocked nights of 21 November to 5 December 2026. Only files that did not exist
        # before are kept; an existing snapshot that changed is still restored (immutability), and the index is
        # restored and rebuilt by the next nightly from the files present.
        keep = {}
        try:
            out = subprocess.run(["git", "ls-files", "--others", "--exclude-standard", "--", str(restore / PRESERVE_NEW)],
                                 cwd=repo, capture_output=True, text=True, check=False).stdout.split()
            for rel in out:
                if KEEP_NAME.match(Path(rel).name):
                    keep[rel] = (repo / rel).read_bytes()
        except Exception as e:  # noqa: BLE001
            print(f"::warning::new analyst snapshots could not be set aside ({type(e).__name__}); the restore removes them")
            keep = {}
        subprocess.run(["git", "checkout", "--", str(restore)], cwd=repo, check=False)
        subprocess.run(["git", "clean", "-fdq", str(restore)], cwd=repo, check=False)
        for rel, body in keep.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_bytes(body)
        if keep:
            print(f"audit: kept {len(keep)} new analyst snapshot file(s) through the restore: {sorted(keep)}")

    prev = {}
    try:
        prev = json.loads(status.read_text())
    except Exception:
        pass
    now = block["ran_at"]
    out = dict(prev)
    out["audit"] = block
    if crit:
        out["last_attempt"] = now
        out["failure_reason"] = "audit: " + ", ".join(crit)
        # last_success preserved from the restored (last good) status
    status.parent.mkdir(parents=True, exist_ok=True)
    status.write_text(json.dumps(out, indent=1))
    print(f"audit [{scope}]: {len(findings)} findings — blocking CRITICAL {crit or 'none'} · "
          f"other-repo CRITICAL {crit_other or 'none'} · xfile {xfile or 'none'} · HIGH {high or 'none'}")
    if crit:
        print("::error::audit CRITICAL — served files restored to last good; status.json names the checks")
    return 1 if crit else 0


if __name__ == "__main__":
    sys.exit(main())
