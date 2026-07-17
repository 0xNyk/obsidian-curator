# curator-agent

**The 4th layer of the Claude + Obsidian memory stack.**

A knowledge graph that grows without curation stops being a brain and becomes a landfill. `curator-agent` is the nightly maintenance pass that keeps retrieval accurate as your vault scales. Three jobs, all dry-run by default:

- **rename** — detect timestamp/category-shaped note titles, propose claim-shaped rewrites (the prose-as-title rule). Fixes wikilinks vault-wide on apply.
- **link** — detect notes making related claims that aren't yet linked, propose wikilinks between them.
- **prune** — surface notes untouched 30+ days with zero inlinks. Hub-aware: never flags your Maps of Content.

Stdlib-only Python. Zero dependencies. Runs in well under a second on a 200-note vault.

## Why this exists

The original 3-layer memory stack ([article](https://x.com/nykdotdev/status/2030904887186514336)) was: session memory (CLAUDE.md + auto-memory), knowledge graph (Obsidian + MCP), ingestion pipeline (brain-ingest).

After 60 days in production, Layer 2 drifted. The ingestion pipeline fed the graph faster than it could be curated, and retrieval precision decayed. The fix wasn't a smarter model — it was a 4th layer that maintains the graph automatically.

## Install

```bash
git clone https://github.com/0xNyk/obsidian-curator
cd obsidian-curator
# no pip install needed — stdlib only
python3 curator/curator_agent.py --self-test
```

## Usage

```bash
# Dry-run report (default — never mutates anything)
python3 curator/curator_agent.py --vault ~/obsidian/your-vault

# Full report with link proposals + prune candidates, written to your vault
python3 curator/curator_agent.py --vault ~/obsidian/your-vault \
  --propose-links --report-prune \
  --report ~/obsidian/your-vault/00-home/curator-log.md

# Apply rename proposals (fixes wikilinks vault-wide)
python3 curator/curator_agent.py --vault ~/obsidian/your-vault --apply-renames
```

## The nightly cron

```cron
# Read the report with your morning coffee
0 4 * * * cd ~/repos/obsidian-curator && /usr/bin/python3 curator/curator_agent.py \
  --vault ~/obsidian/your-vault --propose-links --report-prune \
  --report ~/obsidian/your-vault/00-home/curator-log.md
```

## Safety by design

- **Dry-run by default.** Nothing mutates without an explicit `--apply-*` flag.
- **Hub-aware pruning.** Notes with ≥5 outlinks, `type: moc/index/atlas` frontmatter, or known hub names (`index`, `DIRECTIVE`, etc.) are never flagged — they're navigation entry points, the opposite of dead weight.
- **Protected directories.** Dailies, voice-notes, and templates keep their date/template names; the curator won't "fix" intentional conventions.
- **Rename only promotes usable H1s.** Won't capture a 2,000-character daily-log body or Templater syntax as a filename. (Both real bugs caught on the first run against a live vault.)

## What it does NOT do

- It does not call an LLM. The rename suggestions come from your own note H1s; link proposals from shared title tokens. Deterministic, inspectable, free.
- It does not auto-delete. Prune only *surfaces* candidates for your review.
- It does not require any MCP server, embedding model, or API key.

## How it fits the stack

```
Layer 4: Curator          ← this tool. rename → link → prune → report
Layer 3: Ingestion        brain-ingest: video/audio → structured notes
Layer 2: Knowledge Graph  Obsidian vault + smart-connections/qmd MCP
Layer 1: Session Memory   CLAUDE.md + auto-memory
```

Layer 4 changes the failure mode of Layer 3. Ingestion stops being net-negative around the 100-note mark.

## Support

Maintained by [Nyk](https://nyk.dev). If Obsidian Curator helps your work, [sponsor its continued maintenance](https://github.com/sponsors/0xNyk) or follow [@nykdotdev](https://x.com/nykdotdev).

## License

MIT
