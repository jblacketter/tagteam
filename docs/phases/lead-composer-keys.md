# Phase 91: Enter sends in the lead composer

## Status
- [x] Planning: approved round 1 (2026-12-24)
- [x] Implementation
- [x] Implementation Review: approved round 2 (2026-12-24); gate: 2,915 passed, 7 skipped at `eb11200`
- [x] Complete: merged (PR #81, 2026-12-24)

## Summary
In the cockpit, plain Enter in the lead's message box sends the message and Shift+Enter adds a line.
The arbiter asked for it on 2026-12-24 ("Keyboard" in
[the approved direction](reviewer-view-direction.md)). Enter is much easier to hit than Cmd+Enter,
so the send path is made safe first: one check for the button and the keys, one request per
intentional send, and no lost drafts.

| Key in the lead's message box | Result |
|---|---|
| Enter | Send |
| Shift+Enter | New line (the browser's own behavior) |
| Cmd+Enter, Ctrl+Enter | Send, as today |
| Enter while an input method is composing | Left to the input method |
| Enter held down | One send at most, no new lines |
| Enter while sending is not possible | Nothing is sent, queued or added; the draft stays |

## Scope
1. The key handling above, for `#lead-text` only.
2. One send path with one eligibility check, shared by the button and the keys.
3. Drafts, focus and errors handled as described below.
4. A hint that names both keys, visible before first use.

Not in scope: the note, ruling and other text fields; queueing a message; moving or restyling the
composer; the reviewer view; the server and the API.

## Technical Approach

### What the code does today (`tagteam/data/web/cockpit.js`)
- The key handler calls `sendLead()` directly and never looks at whether Send is disabled. While a
  cycle turn runs, Cmd+Enter still posts and the server refuses it with 409.
- With no conversation yet, `sendLead()` first posts `/api/lead/new`. `LEAD.sending` is not set until
  that answers, so a second press in between can create a second conversation.
- `LEAD.sending` has two writers. `sendLead()` sets it, and every `loadConversation()` overwrites it
  with "is a turn running in this answer". A refresh answered just before the server recorded the turn
  turns Send back on while the request is still in flight.
- A rejected request (server stopped, connection lost) has no handler: `LEAD.sending` stays true.
- Success always empties the box, including anything typed after sending.

### Send path
- New `LEAD.posting`, written only by `sendLead()`. It is set synchronously before the first request,
  covers creating the conversation, and clears on refusal, on error, or once the conversation has been
  reloaded after acceptance (whether or not that reload succeeded). Refreshes cannot clear it.
- New `leadBlocked()`: true when the config is not loaded or not ok, when `LEAD.posting` or
  `LEAD.sending` is true, or when the turn slot is held. `renderLeadGate()` uses it for the button's
  disabled state and `sendLead()` returns early on it, so the two cannot disagree. The button starts
  disabled in the HTML until the first load.
- The conversation id is captured once. If the arbiter switches conversation while a send is in
  flight, the completed send does not pull the page back.
- The server stays the authority. Its slot claim already refuses a second concurrent turn.

### Drafts, focus and errors
- The draft stays in the box until the server accepts it. It is then cleared only if the box still
  holds exactly what was sent. Text edited in the meantime is left whole.
- Refused: the draft stays and the server's reason is shown, as today. Because a refresh can replace
  the status line, a refusal also shows a toast.
- No answer (rejected request): the draft stays, sending is unblocked, the conversation is reloaded,
  and the message says the send could not be confirmed and to check above before sending again. The
  request may have arrived, so it is never retried automatically.
- Clicking Send puts focus back in the box, since disabling the button would drop it. Completion never
  moves focus, so it cannot take it from another field.

### Keys
`keydown` on `#lead-text`:
1. Not Enter: ignore. `isComposing` or `keyCode === 229`: ignore, so confirming a candidate never sends.
2. Shift or Option without Cmd/Ctrl: ignore, so the browser handles it.
3. Otherwise `preventDefault()`, then `sendLead()` unless `e.repeat`.

Paste raises no Enter keydown, so pasted line breaks never send.

### Hint
The placeholder becomes `Message the lead… (Enter to send, Shift+Enter for a new line)`. The existing
hint under the box, shown while it has focus, starts with the same words, because the placeholder
disappears once there is text. The box gets `aria-describedby="lead-hint"`.

## Files
- `tagteam/data/web/cockpit.js`
- `tagteam/data/web/cockpit.html`
- `tests/test_cockpit_composer.py` (new)
- `docs/roadmap.md`, `docs/phases/lead-composer-keys.md`

## Success Criteria
Automated, with the whole shipped page in Chromium and only the network stubbed (the approach of
`tests/test_cockpit_sessions.py`), counting requests:
1. Enter, Cmd+Enter, Ctrl+Enter and the button each make exactly one send with the box's text.
2. Shift+Enter, a composing Enter and `keyCode` 229 send nothing and are not `defaultPrevented`.
3. A repeated Enter, an empty or whitespace-only box, a held slot (cycle turn, gate, other
   conversation), a config that is not ok, and a page not yet loaded send nothing. The draft is
   unchanged, and nothing is sent later when the block clears.
4. Two presses while the first conversation is being created make one `/new` and one `/send`.
5. A refresh answered with "no turn running" while the send is in flight does not enable Send, and a
   second Enter sends nothing.
6. Refusal, a failed `/new` and a rejected request each keep the draft and allow another try.
7. Text edited during the send survives acceptance. Unedited text is cleared.
8. Switching conversation during a send leaves the chosen one on screen.
9. Focus is in the box after a click on Send, and completion does not take it from another field.
10. Enter in the note field behaves as before.

By hand in Brave, because scripted key events do not insert text: type two lines with Shift+Enter,
paste several lines, confirm an input method candidate with Enter, then send with Enter and see one
message in the conversation. This is reported separately from the automated results.

## Closeout
Impl review round 1 found that an answer cut off after its headers read as success, which left Send
disabled after `/api/lead/new`. Fixed there and in `/send`, with regressions.

Checked with real key events in headless Brave against a stubbed network: Shift+Enter, a multi-line
insert, Enter during composition, Enter and held repeats. After the close, the arbiter tried it in his own
Brave (asked to add a line, paste, and send one message to the live lead) and reported that it works.
A real input method was not reported on.

```
Phase report: lead-composer-keys: plan approved r1 · impl approved r2
  plan   1 round · 0 change requests · 0 bounces
  impl   2 rounds · 1 change request · 0 bounces · gate 2 runs, 2m 50s
  time   start→approve 8m 58s · implementation before first submit 4m 38s
```
