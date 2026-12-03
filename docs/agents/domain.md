# Domain Docs

How the engineering skills should consume this repo's domain documentation when exploring the codebase.

## Layout: single-context

```
/
├── GLOSSARY.md          ← created lazily by /grill-with-docs (domain-modeling)
├── docs/adr/            ← created lazily, one file per decision
│   └── 0001-....md
├── AGENTS.md
└── app/
```

There is no `GLOSSARY-MAP.md`: this repo is a single context, not a monorepo.

## Before exploring, read these

- **`GLOSSARY.md`** at the repo root, if it exists.
- **`docs/adr/`**: read ADRs that touch the area you're about to work in.

If any of these files don't exist, **proceed silently**. Don't flag their absence; don't suggest creating them upfront.
The `/domain-modeling` skill (reached via `/grill-with-docs` and `/improve-codebase-architecture`) creates them
lazily when terms or decisions actually get resolved.

## Use the glossary's vocabulary

When your output names a domain concept (in an issue title, a refactor proposal, a hypothesis, a test name),
use the term as defined in `GLOSSARY.md`. Don't drift to synonyms the glossary explicitly avoids.

Terms this project already argues about and will need pinned down — **任务 / 批次 / 排队位置 / 审核闸门 / 提示词改写** —
should be settled in `GLOSSARY.md`, not re-invented per session.

If the concept you need isn't in the glossary yet, that's a signal: either you're inventing language the project
doesn't use (reconsider) or there's a real gap (note it for `/domain-modeling`).

## Flag ADR conflicts

If your output contradicts an existing ADR, surface it explicitly rather than silently overriding:

> _Contradicts ADR-0002 (three-gate moderation), but worth reopening because…_

## Where ADRs must exist before implementation

Three decisions are already forced by the environment and must not be re-litigated silently:

1. **Runtime shape** — one FastAPI service, one serial worker, one ComfyUI instance behind it.
2. **Moderation** — three gates; local classifier is the primary image gate; violating images are never uploaded to a third party.
3. **Deployment** — single machine or LAN only, no public exposure, no accounts.
