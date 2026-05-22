#!/usr/bin/env python3
"""
curator-agent — the 4th layer of the Claude+Obsidian memory stack.

Keeps a knowledge graph coherent so retrieval stays accurate as the vault grows.
Three jobs, all dry-run by default:

  rename  — detect category-shaped / timestamp titles, propose claim-shaped rewrites
  link    — detect notes making related claims, propose wikilinks between them
  prune   — surface notes untouched 30+ days with zero inlinks (archival candidates)

Stdlib only. No external dependencies. Run nightly via cron, read the report with coffee.

Usage:
  curator-agent --vault ~/obsidian/nyk                      # report only (dry-run)
  curator-agent --vault ~/obsidian/nyk --apply-renames      # apply rename proposals
  curator-agent --vault ~/obsidian/nyk --propose-links      # include link proposals
  curator-agent --vault ~/obsidian/nyk --report-prune       # include prune candidates
  curator-agent --vault ~/obsidian/nyk --report out.md      # write report to file
"""

import argparse
import datetime as dt
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

# --- Title classification --------------------------------------------------

TIMESTAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}([_T ]\d{2}[-:]\d{2}([-:]\d{2})?)?$")
# Date-only daily notes (YYYY-MM-DD) are a legitimate convention, not drift.
DAILY_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Directories whose date-named notes are intentional (dailies, voice captures).
PROTECTED_DIRS = {"daily", "dailies", "voice-notes", "journal", "templates"}
# Category-shaped: short, no verb, generic noun phrase ("Memory Systems", "Auth Notes")
GENERIC_CATEGORY_WORDS = {
    "notes", "research", "ideas", "thoughts", "misc", "stuff", "todo", "draft",
    "untitled", "new", "temp", "scratch", "log", "logs", "dump", "inbox",
}
# Claim-shaped titles contain a verb or comparison — they read as sentences.
CLAIM_SIGNALS = re.compile(
    r"\b(beats?|outperforms?|is|are|was|were|should|must|fails?|breaks?|wins?|"
    r"requires?|enables?|prevents?|causes?|means?|needs?|drives?|kills?|"
    r"compounds?|degrades?|scales?|reduces?|increases?|replaces?)\b",
    re.IGNORECASE,
)


def classify_title(stem: str) -> str:
    """Return 'timestamp' | 'category' | 'claim' | 'ok'."""
    s = stem.strip()
    if TIMESTAMP_RE.match(s):
        return "timestamp"
    words = [w for w in re.split(r"[\s\-_]+", s.lower()) if w]
    if not words:
        return "category"
    # A title that reads as a claim (has a verb/comparison) is good.
    if CLAIM_SIGNALS.search(s):
        return "claim"
    # Short generic noun phrases are category-shaped.
    if len(words) <= 3 and any(w in GENERIC_CATEGORY_WORDS for w in words):
        return "category"
    # Single generic word.
    if len(words) == 1 and words[0] in GENERIC_CATEGORY_WORDS:
        return "category"
    return "ok"


# --- Note parsing ----------------------------------------------------------

WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)")
FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


class Note:
    def __init__(self, path: Path, vault: Path):
        self.path = path
        self.rel = path.relative_to(vault)
        self.stem = path.stem
        try:
            self.text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            self.text = ""
        self.mtime = dt.datetime.fromtimestamp(path.stat().st_mtime)
        self.outlinks = set(m.strip() for m in WIKILINK_RE.findall(self.text))
        self.h1 = self._first_h1()
        self.title_class = classify_title(self.stem)

    def _first_h1(self):
        for line in self.text.splitlines():
            if line.startswith("# "):
                h1 = line[2:].strip()
                # Reject H1s that are clearly not titles:
                # - too long (a paragraph got captured, e.g. daily logs with no blank line)
                # - contain markdown structure (##, code, lists) signalling body text
                # - Templater/template syntax
                if len(h1) > 90:
                    return None
                if "<%" in h1 or "{{" in h1 or "##" in h1 or "```" in h1:
                    return None
                return h1
        return None

    @property
    def in_protected_dir(self):
        return any(part in PROTECTED_DIRS for part in self.rel.parts)

    def age_days(self, now: dt.datetime) -> int:
        return (now - self.mtime).days


# --- Curation jobs ---------------------------------------------------------

def load_vault(vault: Path, ignore_dirs):
    notes = []
    for p in vault.rglob("*.md"):
        if any(part in ignore_dirs for part in p.parts):
            continue
        # Skip symlinked-out trees we don't own
        try:
            if p.is_symlink():
                continue
        except OSError:
            continue
        notes.append(Note(p, vault))
    return notes


def job_rename(notes):
    """Propose claim-shaped titles for timestamp/category notes.

    Skips protected dirs (dailies, voice-notes, templates) where date/template
    names are intentional, not drift.
    """
    proposals = []
    for n in notes:
        if n.in_protected_dir:
            continue
        # Date-only dailies are a convention even outside protected dirs.
        if DAILY_DATE_RE.match(n.stem):
            continue
        if n.title_class in ("timestamp", "category"):
            # Suggest the H1 only if it's a usable claim-shaped title.
            suggestion = None
            if n.h1 and classify_title(n.h1) in ("claim", "ok") and n.h1.lower() != n.stem.lower():
                suggestion = n.h1
            proposals.append({
                "note": str(n.rel),
                "current": n.stem,
                "class": n.title_class,
                "suggestion": suggestion,
            })
    return proposals


def job_link(notes, min_shared=2):
    """Propose links between notes sharing >= min_shared meaningful title tokens
    that are not already linked."""
    STOP = {"the", "a", "an", "of", "to", "and", "or", "in", "on", "for", "is",
            "are", "with", "vs", "2026", "2025", "memory", "note", "notes"}

    def tokens(stem):
        return {w for w in re.split(r"[\s\-_]+", stem.lower())
                if len(w) > 2 and w not in STOP}

    tok = {n.rel.as_posix(): tokens(n.stem) for n in notes}
    by_stem = {n.stem.lower(): n for n in notes}
    proposals = []
    seen = set()
    for i, a in enumerate(notes):
        ta = tok[a.rel.as_posix()]
        if not ta:
            continue
        for b in notes[i + 1:]:
            tb = tok[b.rel.as_posix()]
            shared = ta & tb
            if len(shared) >= min_shared:
                # Already linked either direction?
                if b.stem in a.outlinks or a.stem in b.outlinks:
                    continue
                key = tuple(sorted([a.rel.as_posix(), b.rel.as_posix()]))
                if key in seen:
                    continue
                seen.add(key)
                proposals.append({
                    "a": str(a.rel),
                    "b": str(b.rel),
                    "shared": sorted(shared),
                })
    return proposals


# Structural notes that are navigation hubs, not prune candidates, even with
# zero inlinks. They're entry points (MOCs, indexes, directives).
HUB_STEMS = {"index", "directive", "top-of-mind", "polaris", "readme", "moc",
             "home", "_guide", "vault-information-architecture", "orphan-monitor"}
# A note that links out heavily is a Map of Content, not dead weight.
HUB_OUTLINK_THRESHOLD = 5
HUB_TYPES = {"moc", "index", "atlas"}  # frontmatter type: values that mean hub


def _frontmatter_type(text):
    m = FRONTMATTER_RE.match(text)
    if not m:
        return None
    for line in m.group(1).splitlines():
        if line.lower().startswith("type:"):
            return line.split(":", 1)[1].strip().strip("\"'").lower()
    return None


def job_prune(notes, now, age_threshold=30):
    """Surface notes untouched age_threshold+ days with zero inlinks.

    Excludes navigation hubs (MOCs, indexes) — a note with no inlinks but many
    outlinks is an entry point, the opposite of a prune candidate. This guards
    the 'curator almost deleted a load-bearing note' failure mode.
    """
    # Build inlink set: a note is linked if any other note wikilinks its stem.
    linked_stems = set()
    for n in notes:
        for ol in n.outlinks:
            linked_stems.add(ol.lower())
    candidates = []
    for n in notes:
        if n.stem.lower() in linked_stems:
            continue
        if n.stem.lower() in HUB_STEMS:
            continue
        if len(n.outlinks) >= HUB_OUTLINK_THRESHOLD:
            continue  # heavy out-linker = MOC, not dead weight
        if _frontmatter_type(n.text) in HUB_TYPES:
            continue
        if n.in_protected_dir:
            continue  # dailies/templates/voice are intentional, not prunable
        age = n.age_days(now)
        if age >= age_threshold:
            candidates.append({
                "note": str(n.rel),
                "age_days": age,
                "outlinks": len(n.outlinks),
            })
    candidates.sort(key=lambda c: c["age_days"], reverse=True)
    return candidates


# --- Apply (mutations, only with explicit flags) ---------------------------

def apply_renames(vault: Path, proposals, notes):
    """Rename files with claim-shaped suggestions, fixing wikilinks vault-wide."""
    applied = []
    rename_map = {}  # old_stem -> new_stem
    for p in proposals:
        if not p["suggestion"]:
            continue
        old_path = vault / p["note"]
        # Sanitize suggestion into a filename.
        new_stem = re.sub(r"[^\w\s\-,.]", "", p["suggestion"]).strip()[:120]
        if not new_stem or new_stem.lower() == old_path.stem.lower():
            continue
        new_path = old_path.with_name(new_stem + ".md")
        if new_path.exists():
            continue  # collision; skip
        old_path.rename(new_path)
        rename_map[old_path.stem] = new_stem
        applied.append((p["note"], new_stem))
    # Fix wikilinks across the whole vault.
    if rename_map:
        for n in notes:
            np = vault / n.rel
            if not np.exists():
                continue
            text = np.read_text(encoding="utf-8", errors="replace")
            changed = False
            for old, new in rename_map.items():
                pattern = re.compile(r"\[\[" + re.escape(old) + r"(\]\]|\|)")
                if pattern.search(text):
                    text = pattern.sub(r"[[" + new + r"\1", text)
                    changed = True
            if changed:
                np.write_text(text, encoding="utf-8")
    return applied


# --- Report ----------------------------------------------------------------

def build_report(vault, notes, renames, links, prunes, now, did_apply_renames):
    lines = []
    lines.append(f"# Curator Report — {now.strftime('%Y-%m-%d %H:%M')}")
    lines.append("")
    lines.append(f"- Vault: `{vault}`")
    lines.append(f"- Notes scanned: {len(notes)}")
    class_counts = defaultdict(int)
    for n in notes:
        class_counts[n.title_class] += 1
    lines.append(f"- Title classes: " + ", ".join(
        f"{k}={v}" for k, v in sorted(class_counts.items())))
    lines.append("")

    # Rename
    lines.append(f"## Rename ({len(renames)} candidates)")
    if did_apply_renames:
        lines.append(f"**Applied {len(did_apply_renames)} renames** (wikilinks fixed vault-wide).")
        for old, new in did_apply_renames:
            lines.append(f"- `{old}` → `{new}`")
    else:
        actionable = [r for r in renames if r["suggestion"]]
        lines.append(f"{len(actionable)} have a claim-shaped H1 ready to promote (dry-run; pass --apply-renames):")
        for r in actionable[:30]:
            lines.append(f"- `{r['note']}` ({r['class']}) → suggest **{r['suggestion']}**")
        no_suggestion = [r for r in renames if not r["suggestion"]]
        if no_suggestion:
            lines.append("")
            lines.append(f"{len(no_suggestion)} need a human-written claim title (no usable H1):")
            for r in no_suggestion[:20]:
                lines.append(f"- `{r['note']}` ({r['class']})")
    lines.append("")

    # Link
    if links is not None:
        lines.append(f"## Link ({len(links)} proposals)")
        lines.append("Note pairs sharing meaningful title tokens but not yet linked:")
        for lk in links[:40]:
            lines.append(f"- `{lk['a']}` ↔ `{lk['b']}` (shared: {', '.join(lk['shared'])})")
        lines.append("")

    # Prune
    if prunes is not None:
        lines.append(f"## Prune ({len(prunes)} candidates)")
        lines.append(f"Notes untouched 30+ days with zero inlinks (review for archival):")
        for pr in prunes[:40]:
            lines.append(f"- `{pr['note']}` — {pr['age_days']}d old, {pr['outlinks']} outlinks")
        lines.append("")

    lines.append("---")
    lines.append("Generated by curator-agent (the 4th layer of the memory stack).")
    return "\n".join(lines)


def self_test():
    """Inline tests for title classification and hub detection. No vault needed."""
    cases = [
        ("2026-03-28_13-21-32", "timestamp"),
        ("2026-03-02", "timestamp"),
        ("memory graphs beat giant memory files", "claim"),
        ("hybrid retrieval outperforms pure semantic search", "claim"),
        ("Research Notes", "category"),
        ("misc", "category"),
        ("Context Engineering Playbook", "ok"),
    ]
    failures = []
    for stem, expected in cases:
        got = classify_title(stem)
        if got != expected:
            failures.append(f"classify_title({stem!r}) = {got!r}, expected {expected!r}")
    # H1 rejection
    long_h1 = "# " + "x" * 200
    n = type("N", (), {"text": long_h1})()
    if Note._first_h1(n) is not None:
        failures.append("long H1 should be rejected")
    templater = "# <% tp.file.title %>"
    n2 = type("N", (), {"text": templater})()
    if Note._first_h1(n2) is not None:
        failures.append("templater H1 should be rejected")
    if failures:
        print("SELF-TEST FAILED:")
        for f in failures:
            print(f"  - {f}")
        sys.exit(1)
    print(f"SELF-TEST PASSED ({len(cases)} title cases + 2 H1 cases)")


def main():
    ap = argparse.ArgumentParser(description="curator-agent — knowledge graph maintenance")
    ap.add_argument("--self-test", action="store_true", help="Run inline tests and exit")
    ap.add_argument("--vault", help="Path to Obsidian vault root")
    ap.add_argument("--apply-renames", action="store_true",
                    help="Apply rename proposals (default: dry-run report only)")
    ap.add_argument("--propose-links", action="store_true",
                    help="Include link proposals in report")
    ap.add_argument("--report-prune", action="store_true",
                    help="Include prune candidates in report")
    ap.add_argument("--prune-age", type=int, default=30,
                    help="Age threshold in days for prune candidates")
    ap.add_argument("--report", help="Write report to this path (default: stdout)")
    ap.add_argument("--ignore", default=".obsidian,.smart-env,.trash,node_modules",
                    help="Comma-separated dir names to skip")
    args = ap.parse_args()

    if args.self_test:
        self_test()
        return

    if not args.vault:
        ap.error("--vault is required (unless --self-test)")

    vault = Path(os.path.expanduser(args.vault)).resolve()
    if not vault.is_dir():
        print(f"error: vault not found: {vault}", file=sys.stderr)
        sys.exit(1)

    ignore_dirs = set(d.strip() for d in args.ignore.split(",") if d.strip())
    now = dt.datetime.now()

    notes = load_vault(vault, ignore_dirs)
    renames = job_rename(notes)
    links = job_link(notes) if args.propose_links else None
    prunes = job_prune(notes, now, args.prune_age) if args.report_prune else None

    did_apply = []
    if args.apply_renames:
        did_apply = apply_renames(vault, renames, notes)

    report = build_report(vault, notes, renames, links, prunes, now, did_apply)

    if args.report:
        out = Path(os.path.expanduser(args.report))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(report, encoding="utf-8")
        print(f"Report written to {out}")
    else:
        print(report)


if __name__ == "__main__":
    main()
