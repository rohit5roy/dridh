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

1. **Status.** Type `/dridh-status`. A card shows what is waiting for you and the one next action. `/dridh-research`
   lists your researches and what each waits for; `/dridh-docs` lists the documents and which wait for you;
   `/dridh-decisions` lists every decision that waits and names the chat where its form is.
   A phone notification arrives for each decision ("Plan ready", "Research waits", "Report ready", "Document waiting")
   and goes away once it is decided, wherever you decided it. None carries a key or a setting.
2. **A question.** Ask for a research with something missing. One form at a time asks for it, with suggestions, "My own answer" and "I don't know".
3. **The start.** A form shows the question, what will be looked into, who receives data, whether Jev and the search work, and the two models. "Choose other models"
   opens a list with prices. "Start this research" is one choice, then Send. The first time only, a page asks your name; after that the form says "Deciding as <your
   name>." and offers "Change my name".
4. **An outdated form.** Change the plan on the computer, then answer the old form on the phone. Nothing is recorded and no
   message is posted; the fresh form starts with "Your answer wasn't recorded: it changed."
5. **The report.** Nothing asks for you until the report is ready. The form leads with the answer. "Read the report" opens it a part at a time (read it, press Send, and the
   decision comes back). Approve is one choice and Send.
6. **A change.** Choose "Change how it is written" or "Look into something again", press Send, and a second form asks what; it cannot be sent empty.
7. **A document.** When the use cases, the technical design or the plan are in review, a card shows the document, its path, its
   revision and what it decides. "Check it and approve" opens one page with three questions; all three ticked approves it, and
   with fewer the card comes back with what is left. Request changes and Reject ask for a reason.
8. **The evaluator's key.** On OpenCode's own key screen (Integrations, "Dridh: Jev evaluator"), enter the key. A card says it is
   saved and whether the evaluator answers. The key is in no form, message or notification.
9. **A second session.** Open another session in the same project and type `/dridh-decisions`: the card lists what waits and
   names the chat where each form is, with no second copy of a form already on screen.

## What to look for on every screen

- No text cut off at the edge; no sideways scrolling.
- Buttons are easy to press with a thumb (the app's own Next and Send are smaller than 44 px; note it, Dridh cannot resize them).
- The choice reads as a sentence ("Start this research"), not a code.
- Nothing asks for a key, a token or a password.
