# UI transport (dedicated profile)

Fork-only feature. With the default `GEMINI_COOKIE_SOURCE=profile`, tools talk to the real
gemini.google.com UI in a dedicated Chrome profile (`gemini-mcp-login` signs in once) instead of
private HTTP endpoints. `GEMINI_TRANSPORT=http` restores the old transport. Code:
`src/infrastructure/ui_chat_browser.py`. Facts below were observed live (Chromium, Polish UI,
viewport 1400x900, 2026-12-11). Labels are localized, so selectors use tags, roles and order.

## Status per tool

| Tool | UI transport |
|---|---|
| `ask-gemini` single turn, model, thinking, Temporary Chat | done, verified live |
| `ask-gemini` sessions (`start_session` / `session_id`) | done, verified live. Handle = chat id from `/app/<id>`; sessions are saved chats and inherit the model |
| `ask-gemini` `inputs` | done, verified live for a `.txt` file. Local files are uploaded; URLs and text snippets are inlined into the prompt |
| `ask-gemini` `notebook_ids` | rejected in UI mode (not mapped) |
| `run-research` start + status | implemented, **not verified end to end**: see Deep Research below |
| `generate-music` | not done. Menu entry exists (Tools > Create music) |
| `run-task` | not done. Page `/scheduled` has a "create scheduled task" form with a frequency control |
| `generate-image`, `generate-video` | out of scope (still HTTP/native) |
| `get-operation`, `check-quota` | not done. Research handles are `ui-research:<chat id>` and are read through `run-research` |

## Deep Research (what was and was not verified)

Verified in manual probes: Tools > More tools (hover) > Deep Research turns the mode on; sending a query
yields a plan with `deep-research-confirmation-widget`, whose buttons are details, edit plan, start
(the last one starts; the labels are English even in a Polish UI, so use the position).
Not verified: clicking Start through `start_research`, and how a finished report looks. Gemini answered
"unusually high traffic ... at full capacity" during later attempts, so testing stopped. `research_status`
infers `finished` from "no spinner, no plan widget, message actions present", which can misreport
(a plan-edit answer was classified as finished). Treat research results as unverified until checked once.

## Composer map

- Editor: `.ql-editor` (`rich-textarea`). Insert text with `Input.insertText`, send with Enter
  (never match the send button: its `aria-label` is localized).
- Reply: `model-response` elements; the newest is the answer, text in its `message-content`.
  Finished = `message-actions` rendered and no `pending-response`. Count `model-response` before
  sending and require a larger count, or a stale reply is returned.
- Temporary Chat: `temp-chat-button button`. A temporary chat stays on `/app`; a saved chat gets
  `/app/<id>`.
- Mode picker: `bard-mode-switcher button` (toggles; real mouse click needed, `.click()` was flaky).
  `menuitemradio` order: Auto, Hydrogen, Neon, Carbon. Picking closes the menu.
  Thinking submenu = last plain `menuitem` with text; radios after the 4 models, order
  Basic (low), Medium, Extended (high).
- Tools menu: composer button "Upload and tools" (aria-label localized; it sits in the input area).
  Items in order: Upload files, Add from Drive, More upload options, Search Google (checkbox),
  Create image, Create video, Create music (checkboxes), More tools. Hovering "More tools"
  (real `mouseMoved`; click does not open it) adds Canvas, Deep Research, Guided learning.
- Sidebar: sections "Notebooks" and "All" (expandable headers), per-chat "more options" buttons.
- File inputs (hidden, present on load): `images-files-uploader input[type=file]` for documents and code,
  `input[accept="image/*,video/*"]` for images and video. `DOM.setFileInputFiles` works. An attachment is a
  `gem-attachment` in `input-area-v2`, with a `mat-spinner` until uploaded.
- Routes seen: `/app`, `/app/<id>`, `/search`, `/scheduled`, `/notebooks/create`, `/students`.

## Known behavior

- Gemini personal context can leak earlier chats into answers even in Temporary Chat;
  never treat an answer as clean-room.
- Saved (non-temporary) chats stay in history; UI-mode cleanup is not implemented yet.
- Selectors can break on any Gemini UI update; re-probe before assuming a bug elsewhere.
