# Domain Docs

How the engineering skills should consume this repo's domain documentation when exploring the codebase.

## Before exploring, read these

- **`GLOSSARY-MAP.md`** at the repo root: it points at one `GLOSSARY.md` per context (package). Read each one relevant to the topic.
- **`docs/adr/`** at the repo root for system-wide decisions, and **`<package>/docs/adr/`** for decisions scoped to the package you're about to work in.

If any of these files don't exist, **proceed silently**. Don't flag their absence; don't suggest creating them upfront. The `/domain-modeling` skill (reached via `/grill-with-docs` and `/improve-codebase-architecture`) creates them lazily when terms or decisions actually get resolved.

## File structure

This is a multi-context repo:

```
/
├── GLOSSARY-MAP.md
├── docs/adr/                         ← system-wide decisions
├── libraries/{getitune,getidata,model_api,getitrack}/
│   ├── GLOSSARY.md
│   └── docs/adr/                     ← package decisions
└── application/{backend,ui}/
    ├── GLOSSARY.md
    └── docs/adr/
```

`libraries/getitune/docs/design/` holds longer design notes. ADRs are short decision records and go in `docs/adr/` next to it; link to a design note from an ADR when it has the details.

## Use the glossary's vocabulary

When your output names a domain concept (in an issue title, a refactor proposal, a hypothesis, a test name), use the term as defined in the relevant `GLOSSARY.md`. Don't drift to synonyms the glossary explicitly avoids.

If the concept you need isn't in the glossary yet, that's a signal: either you're inventing language the project doesn't use (reconsider) or there's a real gap (note it for `/domain-modeling`).

## Flag ADR conflicts

If your output contradicts an existing ADR, surface it explicitly rather than silently overriding:

> _Contradicts ADR-0007 (event-sourced orders), but worth reopening because…_
