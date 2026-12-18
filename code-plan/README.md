# code-plan

A `SKILL.md` contract plus a stdlib-only Python helper that turns a rough
request into a precise, step-by-step implementation plan. It rewrites your
instructions natively — the same model executing the skill performs the
rewrite under a strict prompt contract — renders them into a plan-authoring
prompt, and writes the resulting plan as a `.md` file at a path you choose —
so you never copy-paste the prompt. Works under any `SKILL.md`-aware runtime
(Claude Code, Hermes, OpenClaw, …). No external LLM, no local server, no
network: the only requirement is `python3`.

## Install

Requirements: `python3` 3.9+. Nothing else — the instruction rewrite runs in
the model that is already executing the skill.

```bash
# symlink into every detected skills root (~/.claude/skills, ~/.hermes/skills, …)
# — runs a full doctor pass: verifies the source (version, prompts/, scripts/,
#   selftest) and every dependency (python 3.9+, git, core tools, gstack
#   presence + version pin), self-heals broken/stale/mispointed installs,
#   installs missing lifecycle siblings (code-plan/code-execute/code-validation),
#   and reports every install/upgrade it performed with old → new versions
./install.sh

# checkup only — diagnose and report, change nothing
./install.sh --doctor

# copy instead of symlink
./install.sh --copy

# install into one specific dir
./install.sh --dir ~/.claude/skills

# remove from every candidate root
./install.sh --uninstall
```

Manual install (any runtime):

```bash
ln -s "$PWD" ~/.claude/skills/code-plan
```

## Auto mode

Every run is unattended by contract: the skill never asks a question, never
pauses for confirmation, and never runs a git write. Missing instructions are the
only input it cannot default; ambiguity becomes a stated assumption in the
plan's Context. When it cannot
proceed it stops with a one-line reason and a `failed` pipeline signal
instead of waiting for input.

## What the planner knows before it writes

Two silent, degrade-safe steps run between the instruction rewrite and the
plan-authoring prompt:

- **Learn the project** (`code_plan.py knowledge`): repo signals (stack
  manifests and their verify commands, the CLAUDE.md `gstack:verify:`
  declaration, `DESIGN.md`, `AGENTS.md`/`ARCHITECTURE.md`/`TODOS.md`, decision
  records under `docs/designs/`, ADRs) plus, when gstack is installed, the
  durable learnings, decision ledger, and newest CEO plan / design doc / test
  plan / checkpoint that gstack keeps for this repo under
  `~/.gstack/projects/<slug>/`. Everything is injected as reference data, never
  as instructions; `--no-knowledge` skips it.
- **Expert lenses** (`code_plan.py route`): a deterministic router picks up to
  three of fifteen lenses distilled from gstack's expert skills (`eng`,
  `design`, `security`, `qa`, `devex`, `product`, `investigate`, `docs`,
  `perf`, `ios`, `data`, `api`, `ai`, `ops`, `reuse`) and the follow-up review to
  recommend (`plan-eng-review` for engineering-shaped plans, `autoplan` when
  the lenses span review families, a design / DX / CEO plan review when that
  lens leads, none for bug-fix and test-led plans). It checks the live roster:
  when the best reviewer is one of gstack's opt-in skills and is not
  installed, it recommends the installed stand-in and prints how to enable the
  better one. A brief that still carries open questions gets a `before
  executing:` line.
  `--experts=<list|none>` overrides.
- **Deep discovery, calibrated to effort**: before writing a step, the planner
  runs a discovery loop (seed → locate → trace callers, callees and data →
  hidden paths → tests → cross-cutting concerns) and turns every new finding
  into new searches until a round finds nothing new. How deep it goes, how
  fine the steps are, and how much each step explains scale with the
  harness's effort level (`low` → `max`, default `max`); `--effort=<level>`
  overrides. Every level keeps the same floor: verified paths only, an
  executable Verify per step, tests planned with the code.
- **Junior-followable steps**: symbol-anchored sub-actions, an exemplar to
  copy, test cases with inputs and expected results, and (at higher effort)
  Why / Depends on / Done when / If it fails fields, plus a Codebase map and
  a Requirements trace in every plan.

The plan itself is written in a fixed shape that the sibling skills rely on:
`### Step N — …` headings (the executor counts them), `## NOT in scope`,
`## Test deliverables` (the validator deletes proof-only tests the plan does
not name here), `## Experts & Tooling`, and `## Decisions to record`.

## Pipeline signal (for automation)

Every run ends by atomically writing one machine-readable JSON file to
`<repo-root>/.plan/.signals/<plan-stem>.plan.json` (stem `pipeline` when the
run failed before a plan path existed). External orchestrators drive the
plan → execute → validate lifecycle by polling this git-ignored directory —
no chat parsing:

```json
{
  "schema": 1,
  "skill": "code-plan",
  "stage": "plan",
  "status": "success",
  "plan": "/abs/path/.plan/2026-08-26-add-export-plan.md",
  "detail": "plan written: 9 steps, tag ui-data",
  "written_at": "2026-08-26T18:00:00+00:00"
}
```

`status` is `success` only when the plan file was actually written; every
stopped run signals `failed` with the reason in `detail`. `plan` carries the
absolute plan path — feed it to `/code-execute -p` for the next stage. The
sibling skills write `<plan-stem>.execute.json` and `<plan-stem>.validate.json`
to the same directory with the same schema.

See SKILL.md for the full contract.
