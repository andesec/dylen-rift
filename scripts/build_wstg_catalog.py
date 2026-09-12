"""Generate the bundled WSTG test catalog from an OWASP/wstg checkout.

Source is the published WSTG v4.2 document (git tag ``v4.2``). The checklist JSON
gives the authoritative test list (id, name, category, objectives, reference);
the per-test Markdown gives the full procedure body. The output is committed so
the runtime never needs the upstream repository.

Usage::

    python scripts/build_wstg_catalog.py /path/to/wstg-checkout

Tiers are a *prioritisation* of test classes by potential impact, not a finding
severity: final severity is rated per confirmed finding. They are deliberately a
single editable table below.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

FRAMEWORK = "WSTG"
VERSION = "4.2"
DOC_ROOT = "document/4-Web_Application_Security_Testing"
CHECKLIST = "checklist/checklist.json"
OUTPUT = Path(__file__).resolve().parent.parent / "app" / "frameworks" / "data" / "wstg_v42.json"

_ID_LINE = re.compile(r"^\|\s*(WSTG-[A-Z]+-\d+)\s*\|", re.MULTILINE)

# Default tier per category, overridden per test where the class is higher risk.
CATEGORY_TIERS = {
    "WSTG-INFO": "low",
    "WSTG-CONF": "medium",
    "WSTG-IDNT": "medium",
    "WSTG-ATHN": "high",
    "WSTG-ATHZ": "critical",
    "WSTG-SESS": "high",
    "WSTG-INPV": "high",
    "WSTG-ERRH": "low",
    "WSTG-CRYP": "medium",
    "WSTG-BUSL": "high",
    "WSTG-CLNT": "medium",
    "WSTG-APIT": "high",
}

TEST_TIERS = {
    "WSTG-CONF-05": "high",
    "WSTG-CONF-10": "high",
    "WSTG-CONF-11": "high",
    "WSTG-ATHN-02": "critical",
    "WSTG-ATHN-04": "critical",
    "WSTG-ATHN-09": "high",
    "WSTG-ATHN-11": "high",
    "WSTG-ATHZ-01": "high",
    "WSTG-ATHZ-02": "critical",
    "WSTG-ATHZ-03": "critical",
    "WSTG-ATHZ-04": "critical",
    "WSTG-ATHZ-05": "high",
    "WSTG-SESS-01": "high",
    "WSTG-SESS-03": "high",
    "WSTG-SESS-05": "high",
    "WSTG-SESS-09": "high",
    "WSTG-SESS-10": "high",
    "WSTG-SESS-11": "high",
    "WSTG-INPV-01": "medium",
    "WSTG-INPV-02": "high",
    "WSTG-INPV-05": "critical",
    "WSTG-INPV-06": "high",
    "WSTG-INPV-07": "high",
    "WSTG-INPV-08": "high",
    "WSTG-INPV-09": "high",
    "WSTG-INPV-10": "high",
    "WSTG-INPV-11": "critical",
    "WSTG-INPV-12": "critical",
    "WSTG-INPV-13": "high",
    "WSTG-INPV-14": "high",
    "WSTG-INPV-15": "high",
    "WSTG-INPV-17": "high",
    "WSTG-INPV-18": "critical",
    "WSTG-INPV-19": "high",
    "WSTG-INPV-20": "critical",
    "WSTG-CRYP-03": "high",
    "WSTG-BUSL-01": "high",
    "WSTG-BUSL-02": "high",
    "WSTG-BUSL-03": "high",
    "WSTG-BUSL-06": "high",
    "WSTG-BUSL-08": "high",
    "WSTG-BUSL-09": "high",
    "WSTG-BUSL-10": "critical",
    "WSTG-CLNT-01": "high",
    "WSTG-CLNT-02": "high",
    "WSTG-CLNT-13": "high",
    "WSTG-APIT-01": "high",
    "WSTG-APIT-02": "critical",
    "WSTG-APIT-99": "high",
}


def _tier(test_ref: str) -> str:
    """Return the prioritisation tier for one test."""
    if test_ref in TEST_TIERS:
        return TEST_TIERS[test_ref]
    return CATEGORY_TIERS[test_ref.rsplit("-", 1)[0]]


def _procedure(path: Path) -> str:
    """Return the test body, dropping the title and the ID table."""
    text = path.read_text(encoding="utf-8")
    start = text.find("\n## ")
    if start != -1:
        return text[start + 1 :].strip()
    return text.strip()


def _index_bodies(root: Path) -> dict[str, str]:
    """Map every WSTG test id to its full Markdown body."""
    bodies: dict[str, str] = {}
    for path in sorted((root / DOC_ROOT).rglob("*.md")):
        if path.name == "README.md":
            continue
        text = path.read_text(encoding="utf-8")
        match = _ID_LINE.search(text)
        if match:
            bodies[match.group(1)] = _procedure(path)
    return bodies


def build(root: Path) -> dict:
    """Assemble the catalog document from a wstg checkout."""
    checklist = json.loads((root / CHECKLIST).read_text(encoding="utf-8"))
    bodies = _index_bodies(root)
    tests: list[dict] = []
    missing: list[str] = []
    seen: set[str] = set()
    ordinal = 0
    for category_name, category in checklist["categories"].items():
        code = category["id"]
        for test in category["tests"]:
            test_ref = test["id"]
            if test_ref in seen:
                continue
            seen.add(test_ref)
            ordinal += 1
            body = bodies.get(test_ref)
            if body is None:
                missing.append(test_ref)
            tests.append(
                {
                    "framework": FRAMEWORK,
                    "version": VERSION,
                    "test_ref": test_ref,
                    "category_code": code,
                    "category": category_name,
                    "title": test["name"],
                    "objective": "\n".join(test.get("objectives", [])),
                    "tier": _tier(test_ref),
                    "url": test["reference"].replace("/stable/", f"/v{VERSION.replace('.', '')}/"),
                    "ordinal": ordinal,
                    "procedure": body or "",
                }
            )
    return {"framework": FRAMEWORK, "version": VERSION, "source": "https://github.com/OWASP/wstg", "tests": tests, "_missing": missing}


def main() -> int:
    """Write the catalog JSON and report coverage of the source document."""
    if len(sys.argv) != 2:
        print("usage: build_wstg_catalog.py /path/to/wstg-checkout", file=sys.stderr)
        return 2
    catalog = build(Path(sys.argv[1]).expanduser().resolve())
    missing = catalog.pop("_missing")
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(catalog, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(catalog['tests'])} tests -> {OUTPUT} ({OUTPUT.stat().st_size} bytes)")
    if missing:
        print(f"missing bodies for: {', '.join(missing)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
