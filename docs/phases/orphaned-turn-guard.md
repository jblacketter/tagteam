# Phase 98: An agent whose runner died still holds the turn (orphaned-turn-guard)

## Status
- [x] Gap reproduced with the real CLIs in a scratch folder (2026-12-30)
- [x] Plan review: approved round 3 (2026-12-30)
- [x] Implementation (2026-12-30); see "As built"
- [x] Implementation review: approved round 3 (2026-12-30)

## Summary
When the process running a headless turn dies, the agent it started can go on working. Tagteam sees that
the *runner* is gone, treats the turn slot as free, and lets a second agent start on the same turn. After
this phase the slot stays taken until that agent is gone, and the arbiter has a safe way to stop it.

Found while reviewing Phase 97 (`docs/phases/review-evidence-and-one-window.md`, "A killed command").
Arbiter request, 2026-12-30.

```
today:   runner dies -> slot looks free -> second agent starts, first one still working
after:   runner dies -> agent still alive? -> slot stays taken -> agent ends, or is stopped -> slot is free
```

## What was measured
The shipped `claim_turn_slot` and `run_process`, a real agent with a three-step shell task, and a signal
sent to the runner during step 1. macOS, 2026-12-30.

| Agent | Signal to the runner | Second claim while the agent lived | What the agent did next |
|---|---|---|---|
| Codex | KILL (2 runs), TERM, HUP | succeeded, 4 of 4 | finished the running command, then died at its next output, 12.4 s after the signal |
| Claude | KILL, TERM | succeeded, 2 of 2 | finished all three steps, 26 s after the signal |

- The test runner has no signal handlers. The real watcher turns TERM into an interrupt, and while it is waiting for
  the agent, that ends the agent. **Not in every moment:** between starting the process and that wait
  (recording the pid, starting threads) an interrupt leaves the agent alive and the slot is released anyway.
  Both statements come from the code, not from this test.
- The watcher has **no HUP handler**, and HUP is what closing its terminal tab sends. So the gap does not
  need a crash.
- Codex dies because its output pipe is broken. That is luck, not a guarantee: the command it is running at that
  moment still finishes, and that command can be the cycle write.

Interactive tabs are not affected, because tagteam does not start those agents.

## Scope
**In:**
1. The slot is not reused while the agent may be alive.
2. `tagteam cancel-turn` can stop such an agent, and never deletes the record of one that may be alive.
3. After a takeover, the turn is checked again before an agent is started.
4. Closing the watcher's terminal tab ends the agent, as Ctrl-C does.
5. Watchers that type into terminals hand over nothing, neither a turn nor a "plan approved" notice, while such an
   agent may be alive.
6. The cockpit says which case it is, and a confirmation acts only on the turn it was shown for.
7. An interrupt at any moment after the agent starts either ends it or leaves a record that holds the slot.

**Out:**
- One-window mode, and anything else from Phase 97.
- Killing a leftover agent automatically. Only the arbiter does that.
- Processes the agent itself started, such as a dev server. Waiting for those could block a project forever.
- Leftover test commands of a pre-check whose runner died. No agent is involved.
- `tagteam serve` stopped during a lead chat. From the code, the chat runs in a daemon thread, so its agent is
  probably left running. Part 1 keeps a second agent from starting there. Ending the chat on shutdown is a
  follow-up.

## Technical Approach

### 1. Who holds the slot (`headless.py`, `procs.py`)
**Only positive evidence counts as gone.** Today a failed probe can look like a death:
- `pid_alive()` returns False when Windows' `tasklist` fails or times out;
- on Linux `identity()` falls back from `/proc` ticks to `ps` text, so one live process can have two identities;
- the `ps` text follows the reader's time zone and language, so one live process can have many identities. A setting such
  as `TZ=XXX0:01` moves it by a single minute, so no rule about "plausible" differences is safe.

New functions in `procs.py`, used by the slot code. `pid_alive()` and `identity()` stay as they are for everyone else.
- `probe(pid)`: `alive`, `dead` or `unknown`. A probe that fails is `unknown`.
- `start_id(pid)`: the process's start in one fixed, tagged form, or None. No fallback from one source to another.
  - macOS and BSD: `utc:<pid>:<text>`, from `ps -o lstart=` always run with `TZ=UTC0` and `LC_ALL=C`;
  - Linux: `ticks:<boot id>:<pid>:<start ticks>`, from `/proc`;
  - Windows: `win:<pid>:<UTC ticks>`, from the creation date.
- `same_process(recorded, now)`: True when equal, False when both have the same tag and differ, None otherwise.

**In the record:** new fields `watcher_start` and `child_start` hold these values. The old `watcher_ident` and `child_ident` are
still written as before, so every current reader, and a tagteam of the version before, still works. `bind_inflight()` compares
the new fields when the record has them and the old ones otherwise, so cancelling a turn with a live owner works for both.

**A record with only the old fields:** equal means the same process. Different means `unknown`, never `gone`, because nobody
knows under which time zone and language it was written. A `dead` pid still counts as gone.

`slot_owner_gone()` keeps its meaning and uses `probe` and `same_process`. A new function `slot_agent_state(marker)` answers for the
recorded agent:

| Marker | Answer |
|---|---|
| `kind: gate` | `none`: no agent, reclaimed as today |
| pid is `dead`, or alive and `same_process` is False | `gone` |
| pid is alive and `same_process` is True | `alive` |
| any probe or comparison without a clear answer, or no recorded start | `unknown` |
| no pid, `spawning: true` | `unknown`: the runner ended between starting the agent and recording it |
| no pid otherwise | `none`: nothing was started |

`claim_turn_slot()` and `slot_status()` share one rule. Reclaim only when
- the owner is definitively gone, **or** the record says `abandoned: true` (part 1b), **and**
- the agent is `gone` or `none`.

Everything else is `SlotBusy`, with a reason that names the pid and `tagteam cancel-turn`. `slot_status()` also returns
`orphan` (`alive`, `unknown` or null).

**The `spawning` field.** Every caller that starts an agent (engine, panel lens, briefer, lead chat) writes
`spawning: true, pid: null, child_ident: null, child_start: null` just before it starts the process, and `spawning: false` together
with the pid. This also closes a small hole in panels, where the marker still names the *previous* lens between two
lenses. If the first write fails, the agent is not started and the turn ends as a failed start.

A marker from an older version has no such field and is reclaimed as today when it has no pid.

### 1b. From start to end without a hole (`run_process`)
Today only the wait is protected. After this phase everything from just before `Popen` until the agent has been reaped is:
- `run_process()` takes a `before_spawn` callback, and wraps start, `on_spawn`, thread start and wait in one block. Any
  exception there, `KeyboardInterrupt` included, kills the process tree and waits for it.
- The claim knows whether its agent is settled: not started (`SpawnError`), or reaped. `before_spawn` marks it unsettled, only
  confirmed reaping or a failed start marks it settled. That also covers an interrupt inside `Popen` itself, where there
  is no process object to kill.
- `release_turn_slot()` with an unsettled claim does **not** delete the record. It writes `abandoned: true` and keeps it. Without
  that, a runner that lives on, such as `serve`, would hold the slot for good, and `--clear-record` would refuse.
- A failed pid update leaves `spawning: true`. If the turn then ends normally, the record goes as usual. If the runner dies, it
  is `unknown`.
- A panel stops at a lens whose agent is unsettled, for example when it survived the kill after a timeout. It starts no further
  lens, writes no verdict, and does not fall back to the ordinary reviewer. The next lens would overwrite the record.

### 2. `tagteam cancel-turn` (`controls.py`)
With a live owner nothing changes for a turn that binds. "Gone" below includes `abandoned: true`.

| Owner | Agent | What it does |
|---|---|---|
| gone | `alive` | stops it: see the order below |
| gone | `gone` or `none` | clears the record, as today |
| gone | `unknown` | keeps the record, says what to look for, and names `--clear-record` |
| alive or unverifiable | does not bind | **keeps** the record. Today it is deleted |

**Stopping a leftover agent, in this order:**
1. Under the writer lock: read the record again, check that it is the expected one, that the agent is `alive`, and on POSIX that
   it leads its own process group, as every agent tagteam starts does. The usual parent check cannot apply.
2. Still under the lock: write the pause marker, then signal. The slot becomes reclaimable the moment the agent dies, so
   the pause has to be there first. If the pause cannot be written, nothing is signalled. This step does not wait for the agent,
   so an agent that is itself waiting for the lock cannot block it.
3. Outside the lock: wait up to 5 s until it is gone.
4. Under the lock: remove the record if it is still the same one. If the agent is still there, the record and the pause stay.

The message says whether the agent had already recorded its entry for that turn.

**`--clear-record`** removes a record that cannot be verified, after the arbiter has checked. It **never signals**. It refuses
when the agent is `alive`, or when the owner is alive and has not abandoned it.

**`--expect <token>`** names the record that is meant, by its `owner_token`. If another turn holds the slot by then, the command
refuses and does nothing. The lead chat's own cancel follows the same rules.

### 3. After a claim (`headless.py`)
The leftover agent may have recorded its verdict after the watcher read the state, and a pause may have been written while
the watcher waited for the lock. After every successful claim, `run_owed_turn()` checks both again. If dispatch is paused, or
`seq`, turn, phase, type, round or status differ from what it was asked to run, it releases the slot and starts nothing. A pause
does not change `seq`, so the watcher keeps the turn as owed and hands it over once after `tagteam resume`.

An `AMEND` in the same moment does not change `seq`, and is still not covered. It is part of the Phase 97 design.

### 4. Closing the terminal (`watcher.py`)
`SIGHUP` gets the handler `SIGTERM` has, unless it is already ignored (`nohup`). POSIX only.

### 5. Watchers that type into terminals (`watcher.py`)
The check goes into `_dispatch()`, before `_handle_ready()` **and** `_handle_done()`. A leftover agent can approve a plan and
stay alive, and `_handle_done()` would then tell the lead to implement at once.

- While there is an `orphan`, `alive` or `unknown`, nothing is handed over. The watcher logs that once per `seq`, notifies once
  with the command to run, and tries again on later looks, the way the gate's latch works.
- When the slot is free, it reads the state again **before** sending. If `seq` has moved on, it drops the old hand-over
  and treats the new state as new. Otherwise it sends once.
- A held "done" notice also waits while dispatch is paused, so that stopping the agent does not release it.
- Any other busy slot behaves as today.

A leftover agent has nobody enforcing its time limit, so a hung one would hold the turn until the arbiter acts. That is
why there is a notification.

### 6. Cockpit and Start
- `liveness` stays `lost` and its card stays. `now.inflight` gains `orphan`. The headline becomes "the process running it is
  gone, but the agent is still working" for `alive`, and "... may still be working" for `unknown`.
- The card offers **Stop the agent** or **Clear the record**, by case, and the confirmation says which. Today it always says that
  nothing is killed.
- Every cancel button sends the token and the operation it was shown with, and they stay fixed while the dialog is open.
  The server passes them on as `--expect` and `--clear-record`. A request without a token is refused with "reload the page".
  So a "clear" confirmed for turn A can neither touch nor stop turn B.
- `launch.py` refuses a Start while the slot is held and says "wait for it to finish". With an `orphan` it gives the reason and
  the command instead, since waiting may not help. `server._slot_view` already passes the reason on.
- `inflight` is not part of the stable read API, so its version does not change.

### Not changed on purpose
The sweeps of gate and panel rows, and `lead_chat.reconcile()`, go by the runner. They may record "the runner failed" while an agent is
still alive. That is bookkeeping. They never free the slot.

## Files
- `tagteam/procs.py`, `headless.py`, `controls.py`, `watcher.py`, `panel.py`, `briefer.py`, `lead_chat.py`, `launch.py`,
  `cockpit_api.py`, `server.py` (the chat's cancel route), `data/web/cockpit.js`
- `tagteam/data/workflows.md` and its managed copy (the `cancel-turn` line), `CLAUDE.md`
- `tests/test_procs.py` (new, or where `procs` is tested now), `test_headless.py`, `test_controls.py`, `test_watcher.py`, `test_panel.py`, `test_lead_chat.py`, `test_briefer.py`,
  `test_cockpit_activity.py`, `test_launchpad.py`. `test_stale_owner_recovered_definitively_only` recovers a live pid by a
  different old-style identity. That is `unknown` now, so the test uses the new fields.

## Tests
- **The gap itself:** a real runner process with a fake agent that ignores the broken pipe, killed with `SIGKILL`. A second
  claim is refused while the agent lives and succeeds after it ends. Written first, and shown to fail on today's code.
- The table in part 1, row by row, including a reused pid.
- Probes, with mocks: `tasklist` failing, `ps` failing, `/proc` ticks against `ps` text, two time zones
  including one that is a minute off (`TZ=XXX0:01`), two languages, an old record that differs. None frees the slot. The same live
  process gives the same `start_id` under every one of these settings.
- An interrupt inside `on_spawn`, during thread start, and inside `Popen`. The agent is ended, or the record stays and holds.
- A panel lens that survives its timeout: no next lens, no fallback, and the record names that lens.
- A pause that cannot be written: no signal, and the record stays.
- A failed pid update, followed by a normal end and by the runner's death.
- A runner that lives on with an abandoned record: `cancel-turn` or `--clear-record` frees the slot.
- A runner killed between starting the agent and recording it, and between two panel lenses.
- Each row of the `cancel-turn` table. An unrelated process with a recorded pid is never signalled. A record that changed
  hands in between is not removed.
- A verdict recorded by the leftover agent just before a takeover: no second agent.
- A pause written between the watcher's check and its claim: nothing starts, and `resume` hands the turn over once.
- The pause exists before the slot can be claimed, checked at the moment of the signal.
- `SIGHUP` to a real watcher process during a turn: the agent ends and the record is gone. With `HUP` ignored, nothing changes.
- A terminal watcher, with `alive` and with `unknown`, for a ready turn and for an approved plan: holds, then hands over once. If a
  verdict arrives meanwhile, the old command is never sent.
- In Chromium: a dialog opened for turn A, turn B takes the slot, confirm. B is untouched, for both operations.
- Start while a leftover agent holds the slot: the answer names the command.
- The cockpit card's three texts, in the existing node and Chromium tests.
- Once before the submission, by hand: the scratch test above with real Codex and real Claude.

## Success criteria
1. After the runner dies in any way, no second agent starts while the first may be alive.
2. When a recorded agent ends, the turn continues without the arbiter doing anything. Where no pid was recorded, or a probe
   gives no clear answer, the arbiter has to clear the record, and every message about it says so.
3. `cancel-turn` stops a leftover agent, or keeps its record and says why. It never does neither.
4. A confirmation never acts on another turn than the one it showed.
5. Normal headless turns, cancels, panels, briefs and lead chats behave as before.

## Risk
The change makes tagteam wait in cases where it used to go on. The worst outcome is a turn held back for no good
reason. `--clear-record` and the reason text are the way out.

## As built
- A stale record that `cancel-turn` clears for a dead runner now returns 0, not 1, since that is what was asked for.
- The briefer used to delete the record itself after a failure. It no longer does; only the release may.
- **Found on the way and fixed:** the chat's Stop button cancelled during its own preview, before the dialog was confirmed, because
  that route ignored `dry_run`.
- The watcher's log survives a closed terminal: a failing `print` no longer interrupts the cleanup.
- Panels and briefs in an event-mode terminal watcher run on a background thread, so an interrupt does not reach them. The
  watcher then stays and waits for them, as before. A second interrupt ends it, and the record holds the slot.

- From the implementation review (round 2): a record that is there but cannot be read holds the turn; an agent under a runner
  that cannot be verified holds terminal hand-overs too; a pause holds what an approval types into a terminal, whatever came
  before it; and a damaged start time, or one that names another pid, is no evidence that a process is gone.

## Settled in review
Round 1: `spawning` in all four callers. Terminal watchers hold for `unknown` too. Dispatch pauses when a leftover agent is stopped.
