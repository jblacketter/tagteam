<p align="center">
  <img src="docs/assets/banner.svg" alt="tagteam: a lead agent submits its work, a reviewer agent asks for changes and then approves, a glowing baton passes between them, and one human breaks the tie" width="100%">
</p>

# Tagteam

**Two AIs hand off the work, one human breaks the tie.** One AI agent plans and builds, a second one reviews, and you are called when they need a decision. Work goes phase by phase through a roadmap, with every round on the record.

New here? Read the loop below, then [get started](#get-started).

## The loop

```mermaid
flowchart LR
    R["Roadmap<br/>next phase"] --> P["Lead writes<br/>the plan"]
    P --> PR["Reviewer reviews<br/>the plan"]
    PR -- "request changes" --> P
    PR -- "approve" --> I["Lead implements"]
    I --> IR["Reviewer reviews<br/>the implementation"]
    IR -- "request changes" --> I
    IR -- "approve" --> R
    PR -. "escalate" .-> A["Arbiter (you)<br/>rules"]
    IR -. "escalate" .-> A
    A -. "request changes (plan)" .-> P
    A -. "approve (plan) /<br/>request changes (impl)" .-> I
    A -. "approve (impl)" .-> R
```

- **Lead** (one AI agent) plans each phase, then implements the approved plan.
- **Reviewer** (a second AI agent) reviews both, and approves, requests changes, or hands the decision to you.
- **Arbiter** (you) enters only when the two cannot settle it. Your ruling takes the reviewer's seat: **request changes** hands the turn back to the lead; **approve** closes the cycle.

Each phase goes through two cycles, **plan** and then **impl** (implementation). A cycle is a sequence of **rounds**: one lead submission and one reviewer response. An approved plan goes on to implementation. After an approved implementation, a normal run stops so that you can choose what is next; a full-roadmap run continues with the next phase.

Why two agents? A second model catches what the first one misses in its own work, and you stop being the one who carries messages between them. [The showcase](docs/showcase.md) has the numbers from tagteam's own development.

## Get started

This is the terminal workflow, the recommended way to use tagteam.

**1. Check what you need**

- Python 3.10 or newer, and git.
- Two agent CLIs, installed and signed in. The usual pair is [Claude Code](https://code.claude.com/docs) (`claude`) and [Codex](https://github.com/openai/codex) (`codex`). Tagteam uses their own sign-in, so it needs no API keys.

**2. Install tagteam**

```bash
uv tool install tagteam    # or: pip install tagteam
```

The agents run `tagteam` themselves in new terminals, so it has to work there too. If you used `pip` in a virtual environment, check that `tagteam --version` runs in a fresh terminal.

If you use Claude Code, also install the plugin. Type these two lines inside Claude Code, once per machine:

```text
/plugin marketplace add jblacketter/tagteam
/plugin install tagteam@tagteam
```

Without the plugin the workflow is the same: setup puts the command in your project, and you type `/handoff` instead of `/tagteam:handoff`. Only the plugin has the session banner and the lead's helper agents. Codex needs no plugin and has no such command: it reads the same rules with `tagteam contract`.

**3. Set up your project**

```bash
cd ~/projects/myproject
tagteam quickstart
```

It asks for two agent names, lead first. Answer `claude` and `codex`. Then it adds the workflow files and sets up three terminals: **Lead**, **Watcher** and **Reviewer**.

| You have | What opens |
|---|---|
| macOS with iTerm2 | three tabs in one window |
| macOS or Linux with tmux | three panes in a session that runs in the background: open it with `tmux attach -t tagteam` |
| macOS with neither | three Terminal.app windows (macOS asks once for permission to control Terminal) |
| anything else, including Windows | nothing: it prints three commands for you to run in terminals you open |

In the first three cases the agents start and get their first message by themselves, so you can skip the *SESSION READY* box that quickstart prints. If an agent did not get the message, or you opened the terminals yourself, paste this into **both** agents:

```text
Read tagteam.yaml to see your role, project instructions in AGENTS.md and CLAUDE.md if present, and docs/workflows.md, then read the handoff contract (`tagteam contract`; in Claude Code: /tagteam:handoff) for the workflow.
```

**4. Say what to build**

Open `docs/roadmap.md` and replace a placeholder with a real phase. Change this:

```markdown
### Phase 1: [Name]
- **Status:** Not Started
- **Description:** [Brief description]
```

to this:

```markdown
### Phase 1: CSV export
- **Status:** Not Started
- **Description:** Download any report as a CSV file.
```

`tagteam roadmap ready` lists the phases that can start, with the name to use: here, `csv-export`.

**5. Start the phase**

In the **Lead** terminal, if your lead is Claude Code, type (without the plugin: `/handoff start csv-export`):

```text
/tagteam:handoff start csv-export
```

If your lead is Codex or another agent, say it in words:

```text
Read the handoff contract (`tagteam contract`), then start the plan cycle for csv-export.
```

**6. What you should see**

The lead writes `docs/phases/csv-export.md` and submits it. The watcher notices and wakes the reviewer, and the turns go back and forth until the plan is approved. Then the lead implements it and the same thing happens again. The run stops when the implementation is approved.

If nothing seems to move, these two say why:

```bash
tagteam state           # whose turn it is
tagteam watch status    # is the watcher running, and what did it do last
```

**If you opened the terminals yourself,** the watcher does not type for you. It notifies you and prints a `Command:` line. Paste that line into the agent whose turn it is, Claude Code or Codex:

```text
Read the handoff contract (`tagteam contract`; in Claude Code: /tagteam:handoff) and handoff-state.json, then act on your turn
```

When the plan is approved, tell the **lead** to go on:

```text
Read the handoff contract (`tagteam contract`; in Claude Code: /tagteam:handoff) and handoff-state.json, then act on your turn. The plan for csv-export is approved: implement it now, then submit the implementation for review using the contract's start impl workflow.
```

<details>
<summary>Choose the terminals yourself, or run each step by hand</summary>

```bash
tagteam quickstart --backend tmux      # or iterm2, terminal, manual

tagteam setup                          # the workflow files
tagteam init                           # asks for the agent names, writes tagteam.yaml
tagteam session start                  # opens the terminals and starts the agents
tagteam session start --no-launch      # opens the terminals only
tagteam session kill                   # closes the session
```

</details>

<details>
<summary>Windows</summary>

Terminal automation needs macOS, or tmux (WSL has it). Without them you can run [headless](#headless-fresh-process-per-turn), which drives no terminals, or use the printed commands: `tagteam quickstart --backend manual`. CI does not test Windows on every change.

</details>

### The commands in Claude Code

Without the plugin, type `/handoff` in place of `/tagteam:handoff`.

| In Claude Code | What it does | Who |
|---|---|---|
| `/tagteam:handoff` | reads the role and the state, then does the right thing | both |
| `/tagteam:handoff start [phase]` | starts a phase with its plan cycle | lead |
| `/tagteam:handoff start [phase] impl` | implements the approved plan and submits it | lead |
| `/tagteam:handoff start --roadmap [phase]` | runs all incomplete phases, in order | lead |
| `/tagteam:handoff status` | shows where things stand | both |

These are Claude Code commands. In Codex, or any other agent, ask for the same thing in words and point it to `tagteam contract`, as in the examples above.

## One cycle

```mermaid
stateDiagram-v2
    [*] --> Submitted: lead SUBMIT_FOR_REVIEW (round 1)
    Submitted --> Submitted: lead AMEND (same round)
    Submitted --> Changes: reviewer REQUEST_CHANGES
    Changes --> Submitted: lead SUBMIT_FOR_REVIEW (round N+1)
    Submitted --> Approved: reviewer APPROVE
    Submitted --> Escalated: reviewer ESCALATE / NEED_HUMAN
    Submitted --> Escalated: REQUEST_CHANGES after 10 consecutive stale rounds (auto)
    Escalated --> Approved: arbiter rules approve
    Escalated --> Changes: arbiter rules request-changes / answers the lead
    Escalated --> Submitted: arbiter answers the reviewer
    Approved --> [*]
```

A cycle ends when the reviewer approves. It comes to you in three cases:

| What happened | What you do |
|---|---|
| The reviewer escalates a disagreement | `tagteam rule approve` or `tagteam rule request-changes --content "..."` |
| The lead re-submitted unchanged content for **10 consecutive stale rounds** | the same |
| An agent asks a question only you can answer | `tagteam rule answer --to lead\|reviewer --content "..."`: the turn goes to the one you answer |

A cycle that keeps making progress can take as many rounds as it needs. With the optional briefer on, `tagteam brief` gives you each side's position, the crux and a recommendation first. More: [escalations](docs/how-tagteam-works.md#escalations).

## Choose how much runs by itself

```mermaid
flowchart LR
    M["Manual<br/>you tell each agent<br/>when it is its turn"] --> W["Watched<br/>tagteam watch drives<br/>your terminals"]
    W --> H["Headless<br/>each turn is a fresh<br/>claude -p / codex exec"]
    H --> C["+ Cockpit & Hub<br/>talk to the lead, launch,<br/>watch and steer"]
```

Every mode is the same loop over the same files.

- **Manual**: no watcher. You tell each agent when it is its turn.
- **Watched** (what `quickstart` sets up): `tagteam watch` types the next command into the right terminal. Add `--confirm` to approve each send, or use `--mode notify` to only be told.
- **Headless**: each turn is a fresh agent process, with no terminals.
- **One window** (`reviewer_runs: inline`): the lead's session runs the reviewer with `tagteam review`. `tagteam session start` then opens the lead's terminal only. When the reviewer needs you, its question appears there and you answer it there. More: [one window](docs/how-tagteam-works.md#one-window).
- **Cockpit and hub**: a browser view on top. [Experimental](#cockpit-and-hub-experimental).

One watcher runs per project. To change its mode, stop the one that `quickstart` started first (Ctrl+C in the Watcher terminal).

You can steer any of them:

```bash
tagteam pause --reason "reviewing by hand"     # hold the next turn; `tagteam resume` lets it go
tagteam interject "prefer the smaller diff"    # a note for the next turn
tagteam orders add "hold the PR for my approval"   # a note for every turn
tagteam orders stop phase                      # stop after each phase (or: roadmap)
```

More: [arbiter controls](docs/how-tagteam-works.md#controls).

### Headless: fresh process per turn

```mermaid
flowchart LR
    W["Watcher<br/>tagteam watch --mode headless"]
    T["Fresh turn process<br/>claude -p / codex exec<br/>skill + state + last rounds"]
    F[("handoff-state.json<br/>docs/handoffs/*.jsonl<br/>.tagteam/tagteam.db")]
    C["Cockpit<br/>tagteam serve --theme cockpit"]
    HUB["Hub<br/>tagteam hub"]
    A["Arbiter (you)"]
    W -- "spawn turn" --> T
    T -- "tagteam cycle add<br/>+ token usage" --> F
    F -- "turn flip" --> W
    F -- "SSE" --> C
    HUB -- "one row per project,<br/>cockpit at /p/id/" --> C
    A -- "pause / interject / rule" --> C
    C -- "same CLI commands" --> F
```

```bash
tagteam watch --mode headless          # only when you ask for it
tagteam tail                           # follow the running turn
```

Each turn runs through the agent's own signed-in CLI (`claude -p` or `codex exec`) with a bounded context: the contract, the state and the last few rounds. Its tokens are recorded. After a plan is approved, the lead implements it without a click; run `tagteam pause` first if you want to read the plan before that.

If a turn fails, the watcher pauses, says why and notifies you. It retries only if you turned that on, and only when the failed turn changed nothing. More: [headless mode](docs/how-tagteam-works.md#headless).

## Cockpit and hub (experimental)

> [!WARNING]
> **The cockpit and the hub are experimental and in progress.** They work and are used in tagteam's own development, but the layout and the behavior change between releases. The terminal workflow above is the recommended path. `tagteam serve` opens the cockpit because it is the default web page, not because it is finished.
>
> If you build on tagteam's JSON, only the fields listed in [the read API](docs/read-api.md) are promised to stay.

**The cockpit** is a browser page for one project. It shows who has the ball, what needs you, the lead's work on the left and each review on the right. You can talk to the lead, start a ready phase, rule on an escalation, and pause.

```bash
tagteam serve                    # http://127.0.0.1:8080, for the project you are in
```

<p align="center"><img src="docs/media/screenshots/cockpit-cycle.png" alt="The cockpit during a handoff: the turn bar says Codex is reviewing round 2, a checks strip shows a passed pre-check, the lead lane on the left shows Claude's two finished turns and the message box, and the reviewer lane on the right shows round 1's decision, Changes requested, with its full text above round 2's running log" width="100%"></p>

<p align="center"><img src="docs/media/screenshots/cockpit-needs-you.png" alt="The cockpit when an escalation needs you: a red Needs you card with the reviewer's reason, a decision brief with both positions and a recommendation, a comment box, and the Request changes and Approve buttons" width="100%"></p>

It can run turns itself (headless), or show the records of a session that runs in terminals. It listens only on your own machine unless you pass `--host`, which also exposes the ability to run agents.

**The hub** lists every project you have set up, with the ones that need you first:

```bash
tagteam hub                      # http://localhost:8090
tagteam hub --list               # the same as text
```

More: [the cockpit](docs/how-tagteam-works.md#cockpit), [talking to the lead](docs/how-tagteam-works.md#lead), [the hub](docs/how-tagteam-works.md#hub), and the older [Saloon](docs/how-tagteam-works.md#saloon) page.

## Optional features

All of these are off until you turn them on.

**Gatekeeper.** A script, not a model, runs your tests and two quick checks before each implementation review. A failure goes straight back to the lead, without spending a reviewer turn. After two failures in a row (you can change the number) the next one goes to the reviewer with the report, so nobody gets stuck. `tagteam gate check` is the lead's own check before submitting. [More](docs/how-tagteam-works.md#gatekeeper)

```yaml
# tagteam.yaml
gatekeeper:
  enabled: true
  on_submit: true                     # run it as part of the lead's submission
  tests:
    command: "python -m pytest -q"
```

**Reviewer panel.** Two or three narrow reviews (correctness, scope, verification) are merged into one reviewer response. Each is its own agent process, so it costs more tokens. `tagteam panel status` shows the last one. [More](docs/how-tagteam-works.md#panels)

```yaml
panel:
  enabled: true
  lenses: [correctness, scope, verification]
```

**Roadmap dependencies.** Add `- **Depends on:** Phase 2` to a phase, and a full-roadmap run never starts it early. `tagteam roadmap board` shows what is ready and what is blocked. Independent phases can run in parallel git worktrees. [More](docs/how-tagteam-works.md#roadmap-dag)

**Helpers for the lead.** The Claude Code plugin includes three small read-only agents: one runs a test, one checks a claim, one searches. They keep long output out of the lead's context. [More](docs/how-tagteam-works.md#controls)

**Background jobs.** `tagteam job start ci-watch --pr 59` waits for CI without using a model, then tells you once. [More](docs/how-tagteam-works.md#controls)

**Measuring.** `tagteam usage` and `tagteam context` show tokens, and `tagteam report --phase P` shows what a phase took. `tagteam bench` replays recorded reviews against other models. [More](docs/how-tagteam-works.md#measuring)

## Upgrading

```bash
pip install -U tagteam                 # or: uv tool upgrade tagteam
tagteam upgrade --preview              # what would change in every project you set up
tagteam upgrade
```

Files you edited are kept and reported, never overwritten. `tagteam doctor` checks a project's setup without changing anything. More: [setup, plugin and upgrades](docs/how-tagteam-works.md#setup).

## Reference

The agents are defined in `tagteam.yaml`. Either one can lead; finish the running cycle before you swap them.

```yaml
agents:
  lead:
    name: claude
  reviewer:
    name: codex
```

<details>
<summary>All commands</summary>

```bash
tagteam quickstart                     # Setup + init + session start
tagteam session start                  # Auto-detect backend, launch agents
tagteam session start --backend manual # Force manual backend
tagteam session start --no-launch      # Create terminals, skip agent launch
tagteam session kill | attach | adopt   # close; attach (tmux); register tabs you opened yourself (iTerm2, Terminal.app)
tagteam init
tagteam setup                          # bring framework files up to the package: refreshes only what tagteam wrote, keeps custom files
tagteam setup --preview                # classify and report, write nothing
tagteam setup --accept docs/workflows.md    # overwrite (or, for a legacy flat skill or a retired template, delete) one custom path: needs it tracked and clean; --force lifts that
tagteam setup --no-plugin              # force vendoring the handoff skill
tagteam hook session-start             # the plugin's SessionStart hook body: cycle banner + version-skew warning
tagteam hook pre-tool-use              # the kit agents' read-only guard (exit 0 rewrite / 3 not a kit agent / 2 deny)
tagteam contract                       # print the handoff contract (for agents without the plugin, e.g. Codex); --path
tagteam migrate                        # migrate a legacy project to tagteam.yaml
tagteam state
tagteam state diagnose
tagteam watch --mode notify
tagteam watch --mode headless          # spawn each turn as a fresh agent process (--turn-timeout MIN, --tail-rounds N, --turn-retries N)
tagteam watch --pidfile                # keep .tagteam/watcher.json for the cockpit's liveness strip
tagteam watch status                   # running? when it last looked, its last dispatch, paused?
tagteam watch log [-n N] [--json]      # what the watcher did (every mode records it), newest last
tagteam tail                           # follow the in-flight headless turn
tagteam review [--question] [--answer ID --by NAME "TEXT"] [--allow-one-more]   # one window: run the reviewer's turn from the lead's session
tagteam cycle rounds --phase P --type plan --tail 3
tagteam pause --reason "..." / tagteam resume / tagteam cancel-turn
tagteam interject "note" [--to lead|reviewer] / --list / --retire ID
tagteam orders [--json] / stop phase|roadmap|--unset / add "note" / remove ID / clear --run   # standing orders
tagteam config keys / set KEY VALUE [--preview] [--expect SHA]   # safe tagteam.yaml edits (comments kept)
tagteam job start ci-watch (--pr N | --run ID | --workflow NAME --ref REF|--sha SHA | --pypi PKG==VER) / list / status / log / cancel
tagteam usage [--by role|cycle|model|kind]... [--json]
tagteam context [--all [N]] [--skills] [--json]   # reads the Claude Code / Codex session logs; writes nothing
tagteam report --phase P [--json]      # read-only phase measurement; paste into the phase doc's closeout
tagteam bench select|run|table         # review bench: dry run unless --yes; ~1 reviewer turn per pair
tagteam serve [--dir DIR] [--theme cockpit|saloon] [--host H] [--port N] [--max-sse N]   # the cockpit (default, experimental); saloon = older dashboard
tagteam lead "message" [--new] [--conversation ID] / --list           # talk to the lead from the terminal
tagteam hub [--list [--json]] [--all] [--port 8090]                   # all registered projects; cockpits at /p/<id>/
# another dashboard reading tagteam: the versioned read API (api_version in /api/hub/info, /api/cockpit/info): docs/read-api.md
tagteam registry list [--json] | unregister PATH
tagteam brief [--list | --generate | --event KEY]
tagteam gate check [--skip-tests] | run | status [--json] | list   # gatekeeper pre-checks (opt-in `gatekeeper:` block; `on_submit: true` gates from `cycle add`)
tagteam panel run | status [--json] | list | lenses | preview --lens L   # reviewer panel (opt-in `panel:` block)
tagteam rule approve|request-changes|answer [--content ...] [--to lead|reviewer]
tagteam rollback 0.8.0 [--yes]
tagteam roadmap phases | queue [start] | board [--json] | check | graph [--mermaid] | ready [--json] [--roadmap-only] | resume
tagteam roadmap worktree <phase> [--from REF] [--target BRANCH] | --remove [--force]   # parallel phases (3.4)
tagteam roadmap worktrees [--json]
tagteam tui                            # optional Textual TUI (pip install 'tagteam[tui]')
tagteam upgrade [--preview]            # migrate every registered project to the installed package (never accepts; prints the per-path accept line)
tagteam --version                      # version, and the directory this tagteam was imported from (also -V, version)
tagteam doctor [dir] [--json]          # read-only: another tagteam in the project's .venv (version differs → warn), legacy workflow findings, per-role executables (desktop/headless), instruction sources, tool config names
tagteam --help
```

</details>

**More:**

- [How tagteam works](docs/how-tagteam-works.md): the long version, and every file tagteam writes.
- [Workflows](docs/workflows.md): the guide that setup installs in your project.
- [Showcase](docs/showcase.md): one real cycle, and the numbers from this repository.
- [Read API](docs/read-api.md): for another dashboard that reads tagteam.
- [Diagrams and screenshots](docs/media/README.md) and the [roadmap](docs/roadmap.md).

## License

Apache License 2.0 — see [LICENSE](LICENSE) and [NOTICE](NOTICE). Tagteam is open
source and free to use, modify, and redistribute. The license asks that the copyright
and NOTICE attribution travel with the code, that modified files say they were changed,
and it includes an express patent grant. If tagteam is useful to you, a link back to
this repository is appreciated (see [CITATION.cff](CITATION.cff) or GitHub's "Cite this
repository" button). Releases up to and including 3.1.0 were published under MIT and
remain available under that license.
