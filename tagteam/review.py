"""Phase 99: `tagteam review`. The lead's own session runs the reviewer's owed turn, once.

No watcher and no second terminal. `HeadlessEngine.run_owed_turn()` does the work; this module
decides whether it may start, delivers the arbiter's answer, and says what came of it.

The order is the point. The turn slot is claimed FIRST; then `_Run.commit()` checks everything
again under the writer lock and stores the answer, so a refusal has stored nothing and a stored
answer is never sent twice. Every output ends with one fixed line, `review: <result> …`."""

from __future__ import annotations

import json
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path

from tagteam import questions
from tagteam.questions import Question

APPROVED, FAILED, REFUSED, LEADS_TURN, NEEDS_ARBITER = 0, 1, 2, 10, 20
WORDS = {APPROVED: "approved", FAILED: "failed", REFUSED: "refused", LEADS_TURN: "changes-requested",
         NEEDS_ARBITER: "needs-arbiter"}
MAX_REJECTIONS = 4

USAGE = """Usage: tagteam review
       tagteam review --question
       tagteam review --answer ID [--by NAME] "<text>"      (or the text on stdin)
       tagteam review --allow-one-more [--by NAME]
  Run the reviewer's owed turn once, in this session, and print the verdict.
  --question        what is waiting for the arbiter; reads only
  --answer          the arbiter's answer to question ID, then the review runs again
  --allow-one-more  one review beyond the limit of 4 requests for changes in a cycle
  Exit: 0 approved, 10 the turn is the lead's, 20 the arbiter is needed, 1 failed, 2 refused"""


class Stop(Exception):
    """Nothing was started. `code` says who has to act."""

    def __init__(self, why: str, code: int = REFUSED, question: Question | None = None):
        super().__init__(why)
        self.code = code
        self.question = question


def _rejections(rounds: list[dict]) -> int:
    from tagteam.cycle import RULING_PREFIX
    return sum(1 for e in rounds if e.get("role") == "reviewer" and e.get("action") == "REQUEST_CHANGES"
               and not str(e.get("content") or "").startswith(RULING_PREFIX))


def _stored_for(q: Question, rows: list[dict]) -> dict | None:
    """The answer already stored for what was asked, whatever its id was then."""
    return next((r for r in rows if r["retired_ts"] is None and r["answer"].get("event") == q.event
                 and r["answer"].get("born") == q.born), None)


def _unfinished(root: str, phase: str, ctype: str, st: dict, rounds: list[dict], row: dict | None) -> bool:
    """Did a run die inside `cycle.rearm()`, after storing `row`, the answer to a RECORDED question?
    Then the cycle's status file is ahead of the state file, or of the database. Only what this
    answer left behind counts: a state that is neither the one it was given in nor the finished one
    was changed by someone else, and stays."""
    from tagteam.cycle import FILES_ONLY, read_status
    if row is None:
        return False
    a, observed = row["answer"], json.loads(row["observed_state"])
    if a.get("event") != questions.event_of(phase, ctype, rounds[a["entries"] - 1]):
        return False
    in_file = read_status(phase, ctype, root, conn=FILES_ONLY) or {}
    if (in_file.get("state"), in_file.get("ready_for")) != ("in-progress", "reviewer"):
        return False
    if all(st.get(k) == observed.get(k) for k in ("phase", "type", "round", "status", "result", "turn")):
        return True
    return (st.get("turn"), st.get("status")) == ("reviewer", "ready") \
        and (read_status(phase, ctype, root) or {}).get("state") in ("needs-human", "escalated")


def _gate_decided(root: str, phase: str, ctype: str, rounds: list[dict]) -> str | None:
    """Why the pre-check still stands between the submission and the reviewer, or None."""
    from tagteam import cycle, db, gatekeeper
    if not gatekeeper.load_spec(root).applies_to(ctype):
        return None
    last = max((i for i, e in enumerate(rounds) if e.get("action") == "SUBMIT_FOR_REVIEW"), default=0)
    passes = [e for e in rounds[last:] if e.get("action") == cycle.GATE_PASS]
    if passes:
        conn = db.connect(project_dir=root)
        try:
            decided = gatekeeper.decided_by_event(conn, phase, ctype)
        finally:
            conn.close()
        if any(decided.get(e.get("gate_event"), "pass") == "pass" for e in passes):
            return None
    return "the pre-check has not passed this submission yet: run `tagteam gate run`, then `tagteam review`"


@dataclass
class _Run:
    root: str
    by: str
    answer_id: str | None = None
    text: str = ""
    allow: bool = False
    stored: bool = False            # the answer is in the database: never send it again
    engine: object = None
    # the submission this run is for
    phase: str = ""
    type: str = ""
    round: int = 0
    born: str = ""
    entries: int = 0
    unfinished: bool = False        # an earlier run died while handing the turn over

    # -- may it start? -----------------------------------------------------

    def check(self) -> tuple[Question | None, dict | None]:
        """Everything that can say no. Called before the claim, to refuse cheaply, and again by
        `commit()`, where it counts and where the submission must still be the one of the first
        call. (question to settle, its stored answer)"""
        from tagteam import db, gatekeeper, headless as h, panel
        from tagteam.state import read_state
        st = read_state(self.root) or {}
        phase, ctype = st.get("phase"), st.get("type")
        if not phase or not ctype:
            raise Stop("no active cycle")
        rounds = questions.entries(self.root, phase, ctype)
        self._same_submission(phase, ctype, rounds)
        conn = db.connect(project_dir=self.root)
        try:
            rows = questions.answers(conn, phase, ctype)
        finally:
            conn.close()
        q = questions.current(self.root)
        stored = _stored_for(q, rows) if q else None
        pause = h.read_pause(self.root)
        own_pause = bool(pause and q and q.pause_id and pause.get("pause_id") == q.pause_id)

        if self.answer_id:
            same = [r for r in rows if r["answer"].get("question") == self.answer_id]
            if same or stored:
                raise Stop("already stored")
            if q is None:
                raise Stop("nothing is waiting for an answer")
            if q.id != self.answer_id:
                raise Stop(f"{self.answer_id} is not the open question; {q.id} is", question=q)
        elif q and not stored:
            raise Stop("the reviewer is waiting for the arbiter", NEEDS_ARBITER, q)
        if pause and not own_pause:
            raise Stop(f"dispatch is {h.describe_pause(pause)}; the arbiter releases it with `tagteam resume`")
        self.unfinished = _unfinished(self.root, phase, ctype, st, rounds, questions.owed(rows, rounds))
        if not (q and q.recorded) and not self.unfinished and gatekeeper.current_submission(self.root) is None:
            raise Stop(f"it is not the reviewer's turn ({phase}_{ctype}: turn {st.get('turn') or 'none'}, "
                       f"status {st.get('status')})")
        why = _gate_decided(self.root, phase, ctype, rounds)
        if why:
            raise Stop(why)
        if panel.load_spec(self.root).applies_to(phase, ctype):
            raise Stop("the reviewer panel is on for this cycle, and only a watcher runs it")
        permitted = self.allow or self.answer_id or questions.owed(rows, rounds)
        if _rejections(rounds) >= MAX_REJECTIONS and not permitted:
            raise Stop(LIMIT_TEXT.format(n=_rejections(rounds)), NEEDS_ARBITER)
        self.phase, self.type, self.round = phase, ctype, questions.round_of(rounds)
        self.born, self.entries = questions.born(rounds), len(rounds)
        return q, stored

    def _same_submission(self, phase: str, ctype: str, rounds: list[dict]) -> None:
        """The first check decides what this run is for. After it only an AMEND may be added."""
        if not self.phase:
            return
        now = (phase, ctype, questions.round_of(rounds), questions.born(rounds))
        if now != (self.phase, self.type, self.round, self.born) \
                or any(e.get("action") != "AMEND" for e in rounds[self.entries:]):
            raise Stop(f"the submission changed while the review was starting: it was {self.phase}_{self.type} "
                       f"r{self.round}, now {phase}_{ctype} is at r{now[2]}. Run `tagteam cycle rounds` and decide again")

    def commit(self) -> dict:
        """Under the writer lock, holding the slot. Storing the answer is the commit point; what
        follows it can be repeated, and is, when an earlier run died in between."""
        from tagteam import controls, cycle, db, headless as h
        from tagteam.state import read_state
        q, stored = self.check()
        note_id = stored["id"] if stored and stored["delivered_ts"] is None else None
        if self.answer_id:
            note_id = controls.store_answer(
                self.root, text=self.text, by=self.by, to="reviewer", state=read_state(self.root) or {},
                phase=self.phase, ctype=self.type, round_=self.round, ref=f" to {q.id}",
                answer={"question": q.id, "event": q.event, "born": self.born, "round": self.round,
                        "entries": self.entries, "asked": None if q.recorded else q.text})
            self.stored = True
        if note_id is None:                     # a stored answer that a failed run did not deliver
            note_id = self._undelivered()
        self.stored = self.stored or note_id is not None
        self.engine.required_note = note_id
        if q and q.recorded:
            cycle.rearm(self.phase, self.type, "reviewer", self.by, self.root)
        elif self.unfinished:
            cycle.finish_rearm(self.phase, self.type, self.by, self.root)
        elif q and q.pause_id:
            h.clear_pause(self.root, expect=q.pause_id)
        try:
            conn = db.connect(project_dir=self.root)
            try:
                questions.retire_ended(conn, self.root, self.phase, self.type, h._now_iso())
                if self.allow:
                    db.add_diagnostic(conn, "review_limit_extended", {
                        "by": self.by, "phase": self.phase, "type": self.type, "round": self.round}, h._now_iso())
                conn.commit()
            finally:
                conn.close()
        except Exception as e:                  # bookkeeping: the answer, if any, is stored
            print(f"note: {type(e).__name__}: {e}", file=sys.stderr)
        return read_state(self.root) or {}

    def _undelivered(self) -> int | None:
        from tagteam import db
        rounds = questions.entries(self.root, self.phase, self.type)
        conn = db.connect(project_dir=self.root)
        try:
            row = questions.owed(questions.answers(conn, self.phase, self.type), rounds)
        finally:
            conn.close()
        return row["id"] if row else None

    # -- what came of it ---------------------------------------------------

    def outcome(self, result) -> tuple[int, list[str]]:
        """(exit code, lines) from what is RECORDED for the submission this run was for."""
        from tagteam import headless as h
        from tagteam.cycle import read_status
        rounds = questions.entries(self.root, self.phase, self.type)
        verdict = questions.answered_after(rounds, self.entries) if questions.born(rounds) == self.born else None
        ok = result is not None and result.outcome == h.OUTCOME_OK
        lines: list[str] = []
        if not ok:
            lines.append(f"The run failed: {result.outcome}: {result.reason}" if result is not None
                         else "The run was interrupted.")
            if result is not None:
                lines.append(f"log: {result.log_path}")
        if questions.born(rounds) != self.born or questions.round_of(rounds) != self.round:
            return FAILED, lines + ["The cycle has moved on since this review started. Do not act on this result; "
                                    "read `tagteam cycle rounds`."]
        if verdict is not None:
            lines += [f"{verdict.get('action')} by {verdict.get('updated_by') or self.engine.names['reviewer']}, round {self.round}:", "",
                      str(verdict.get("content") or "(no text)")]
        if any(e.get("action") == "AMEND" for e in rounds[result.entries_seen if result is not None else self.entries:]):
            lines += ["", "note: the submission was amended during the review. The result may not cover the amendment; "
                          "after an approval, take that to the arbiter."]
        if not ok:
            if verdict is not None:
                return FAILED, lines + ["", "The verdict above IS recorded. Do not run the review again."]
            q = questions.current(self.root)
            if q is not None and result is not None and q.event == result.stem:
                return NEEDS_ARBITER, _show(self.root, q)
            slot = h.load_inflight(self.root)
            if slot is not None and h.slot_hold(slot)[0]:
                return FAILED, lines + [f"No verdict is recorded, and the reviewer may still be working: {h.slot_hold(slot)[1]}. "
                                        "Start nothing until that is settled."]
            return FAILED, lines + ["No verdict is recorded, and the reviewer's process has ended. The arbiter may allow "
                                    "another run (`tagteam resume` if dispatch is paused, then `tagteam review`)."]
        status = read_status(self.phase, self.type, self.root) or {}
        where = (status.get("state"), status.get("ready_for"))
        if where[0] == "approved":
            return APPROVED, lines
        if where == ("in-progress", "lead"):
            return LEADS_TURN, lines
        if where[0] in ("needs-human", "escalated"):
            q = questions.current(self.root)
            return NEEDS_ARBITER, _show(self.root, q) if q else lines
        return FAILED, lines + [f"The cycle is {where[0]!r}, which this command does not expect after a review."]


LIMIT_TEXT = ("The reviewer has asked for changes {n} times in this cycle. Going on is the arbiter's decision: settle it "
              "with the lead, or allow one more review with `tagteam review --allow-one-more --by <name>`.")


def _show(root: str, q: Question) -> list[str]:
    from tagteam import headless as h
    if q.recorded:
        head = f"The reviewer needs the arbiter ({q.action}, round {q.round}):"
    else:
        head = f"The reviewer ended without recording a verdict (round {q.round}). It said:"
    lines = [head, "", q.text or "(no text)", ""]
    if q.amended:
        lines += ["The submission was amended after this was said."]
    lines += [f"question: {q.id}", f'answer:   tagteam review --answer {q.id} --by <name> "<the arbiter\'s words>"']
    if q.recorded:
        lines += ["or close:  tagteam rule approve | tagteam rule request-changes --content \"…\""]
    if _rejections(questions.entries(root, q.phase, q.type)) >= MAX_REJECTIONS:
        lines += [f"Answering starts one more review, beyond the limit of {MAX_REJECTIONS}."]
    pause = h.read_pause(root)
    if h.is_operator_pause(pause):
        lines += [f"Dispatch is also {h.describe_pause(pause)}: `tagteam resume` comes first."]
    return lines


def _question(root: str, out) -> int:
    """`--question`: reads only, and creates nothing. The database only through `connect_for_read`,
    a cycle's status only from its file."""
    from tagteam import db
    from tagteam.cycle import FILES_ONLY, read_status
    from tagteam.state import read_state
    st = read_state(root) or {}
    phase, ctype = st.get("phase"), st.get("type")
    rounds = questions.entries(root, phase, ctype) if phase and ctype else []
    rows: list[dict] = []
    conn, _note = db.connect_for_read(project_dir=root) if rounds else (None, None)
    if conn is not None:
        try:
            rows = questions.answers(conn, phase, ctype)
        except sqlite3.Error:       # an older database has no such notes
            pass
        finally:
            conn.close()
    q = questions.current(root)
    answered = _stored_for(q, rows) if q else questions.owed(rows, rounds)
    if answered:
        print(f"{q.id if q else answered['answer'].get('question')} is answered; `tagteam review` delivers the answer.", file=out)
        return 0
    if q:
        print("\n".join(_show(root, q)), file=out)
        return NEEDS_ARBITER
    status = (read_status(phase, ctype, root, conn=FILES_ONLY) or {}) if rounds else {}
    n = _rejections(rounds)
    if n >= MAX_REJECTIONS and (status.get("state"), status.get("ready_for")) == ("in-progress", "reviewer"):
        print(LIMIT_TEXT.format(n=n), file=out)
        return NEEDS_ARBITER
    print("Nothing is waiting for the arbiter.", file=out)
    return 0


def _notify(message: str) -> None:
    try:
        from tagteam.watcher import notify_macos
        notify_macos("Tagteam", message)
    except Exception:
        pass


def review_command(args: list[str], project_root: str | Path | None = None, out=None, stdin=None) -> int:
    from tagteam import controls, watcher
    out = out or sys.stdout
    try:
        opts, pos = controls._parse(args, {"--answer", "--by"}, {"--question", "--allow-one-more", "-h", "--help"})
    except ValueError as e:
        print(f"{e}\n{USAGE}", file=out)
        return REFUSED
    if opts.get("-h") or opts.get("--help"):
        print(USAGE, file=out)
        return 0
    root = str(Path(controls._root(project_root)).resolve())
    if opts.get("--question"):
        return _question(root, out)
    run = _Run(root, controls._who(opts.get("--by")), answer_id=opts.get("--answer"), allow=bool(opts.get("--allow-one-more")))
    if run.answer_id:
        stdin = stdin or sys.stdin
        run.text = (" ".join(pos) or ("" if stdin.isatty() else stdin.read())).strip()

    def finish(code: int, lines: list[str], answer: str | None = None) -> int:
        if lines:
            print("\n".join(lines), file=out)
        if answer:
            print(f"answer: {answer}", file=out)
        print(f"review: {WORDS[code]}" + (f" {run.phase}_{run.type} r{run.round}" if run.phase else ""), file=out, flush=True)
        if code in (FAILED, NEEDS_ARBITER):
            _notify("The reviewer needs you" if code == NEEDS_ARBITER else "The review did not finish")
        return code

    def refused(why: str, code: int = REFUSED, question: Question | None = None) -> int:
        shown = _show(root, question) if question else []
        if not run.answer_id:
            return finish(code, shown or [why])
        if why == "already stored":
            return finish(code, [], "already stored; do not send it again")
        return finish(code, shown, f"not stored ({why})")

    if pos and not run.answer_id:
        return refused(f"unexpected argument {pos[0]!r}")
    if run.answer_id and not run.text:
        return refused("the answer has no text")

    other = watcher.other_live_watcher(root)
    lock = None if other else watcher.acquire_watcher_lock(root, watcher.REVIEW_MODE)
    if lock is None:
        return refused(watcher._refusal(other or watcher.read_watcher_lock(root)))
    try:
        watcher._install_sigterm_as_interrupt()
        return _locked(run, finish, refused)
    finally:
        lock.release()


def _locked(run: _Run, finish, refused) -> int:
    """Holding the watcher lock."""
    from tagteam import headless as h
    from tagteam.config import get_agent_names, read_config
    from tagteam.questions import NotesUnavailable

    def stored() -> str | None:
        return "stored" if run.stored else None

    config = read_config(Path(run.root) / "tagteam.yaml")
    if not config:
        return refused("tagteam.yaml is missing or cannot be read")
    lead, reviewer = get_agent_names(config)
    engine = run.engine = h.HeadlessEngine(run.root, config, lead_name=lead or "lead", reviewer_name=reviewer or "reviewer",
                                           log=lambda m: print(m, file=sys.stderr, flush=True), notify=lambda *_: None)
    problems = engine.validate(("reviewer",))
    if problems:
        return refused("; ".join(problems))
    engine.strict_notes = engine.keep_question = True
    engine.marker_fields = {"runner": "review"}
    result = None
    try:
        run.check()
        from tagteam.state import read_state
        state = {**(read_state(run.root) or {}), "turn": "reviewer"}   # a recorded question: `commit` hands the turn over
        result = engine.run_owed_turn(state, commit=run.commit)
    except Stop as e:
        return refused(str(e), e.code, e.question)
    except NotesUnavailable as e:
        return finish(FAILED, [f"The reviewer was not started: {e}."], stored())
    except KeyboardInterrupt:
        pass
    except Exception as e:
        if run.answer_id and not run.stored:
            return refused(f"{type(e).__name__}: {e}")
        return finish(FAILED, [f"The reviewer was not started: {type(e).__name__}: {e}"], stored())
    else:
        if result is None:
            why = engine.not_started or "nothing was started"
            if run.stored:
                return finish(FAILED, [f"The reviewer was not started: {why}."], stored())
            return refused(why)
    code, lines = run.outcome(result)
    return finish(code, lines, stored())
