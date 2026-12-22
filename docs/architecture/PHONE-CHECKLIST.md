# Dridh from an Android phone: manual checklist

Dridh puts everything a person must see or decide into the session's chat, so the OpenCode phone app shows what the desktop
app and the terminal show. This list is the check to run by hand on a real phone before a release that changes the chat forms.
The same journey runs in CI against a real OpenCode server (`dridh/tests/e2e/chat_journey.py`) and its phone-size screenshots
(`dridh/tests/e2e/phone/shots.cjs`) are the reference for what each step should look like. Dridh supports OpenCode 2.6 and later only.

## Set up

1. On the computer, in the project, start the server and pair the phone:

   ```bash
   opencode serve --hostname 0.0.0.0 --port 4096
   opencode pair --remote
   ```

2. In the OpenCode app on the phone, scan the code. Open the project, then a session on the `dridh/coordinator` agent.
3. A key never goes through the chat: set a provider key on the computer (`dridh settings`), not from the phone.

## The journey

Take one screenshot per step (the CI screenshots are named `phone-<step>-<light|dark>.png`) and tick each line.

1. **Status.** Type `/dridh-status`. A card shows what is waiting for you and the one next action.
2. **The plan.** A form "The research plan is waiting for you" appears. One choice, then Next and Send. The name page says
   "Deciding as <your name> (change it in the name field)." and is asked the first time only. After you answer, Dridh says in
   the chat: `Dridh: you answered "<choice>" for RS-N — continuing.`
3. **An outdated form.** Change the plan on the computer, then answer the old form on the phone. Nothing is recorded, Dridh says
   why, and a fresh form for the new revision appears.
4. **A limit.** When research pauses at a limit, the form asks for the new limit only after you choose to raise it.
5. **The dossier.** When a dossier enters review, its report is written before the form is offered. Approve is available once
   the report exists.
6. **Reject.** Choose Reject (or Request changes): a reason is asked, and the form cannot be sent without one.
7. **A second session.** Open another session in the same project and type `/dridh-decisions`: the card lists what waits, with no
   second copy of a form already on screen.

## What to look for on every screen

- No text cut off at the edge; no sideways scrolling.
- Buttons are easy to press with a thumb (the app's own Next and Send are smaller than 44 px; note it, Dridh cannot resize them).
- The choice reads as a sentence ("Start research with this plan"), not a code.
- Nothing asks for a key, a token or a password.
