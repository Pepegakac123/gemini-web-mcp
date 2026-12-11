# UI transport (dedicated profile)

Fork-only feature. With the default `GEMINI_COOKIE_SOURCE=profile`, tools talk to the real
gemini.google.com UI in a dedicated Chrome profile (`gemini-mcp-login` signs in once) instead of
private HTTP endpoints. `GEMINI_TRANSPORT=http` restores the old transport. Code:
`src/infrastructure/ui_chat_browser.py`. Facts below were observed live (Chromium, Polish UI,
viewport 1400x900, 2026-12-11). Labels are localized, so selectors use tags, roles and order.

## Status per tool

| Tool | UI transport |
|---|---|
| `ask-gemini` (single turn, model, thinking, Temporary Chat) | done |
| `ask-gemini` sessions (`start_session`/`session_id`) | planned: keep chat URL `/app/<id>`, reopen it |
| `ask-gemini` `inputs` (files/images) | planned: composer upload input + `DOM.setFileInputFiles` |
| `ask-gemini` `notebook_ids` | planned: sidebar "Notebooks" section, `/notebooks/...` |
| `run-research` | planned: Tools > More tools > Deep Research, async handle |
| `generate-music` | planned: Tools > Create music |
| `run-task` | planned: `/scheduled` |
| `generate-image`, `generate-video` | out of scope for now (still HTTP/native) |
| `get-operation`, `check-quota` | planned: need UI-derived equivalents |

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
- Routes seen: `/app`, `/app/<id>`, `/search`, `/scheduled`, `/notebooks/create`, `/students`.

## Known behavior

- Gemini personal context can leak earlier chats into answers even in Temporary Chat;
  never treat an answer as clean-room.
- Saved (non-temporary) chats stay in history; UI-mode cleanup is not implemented yet.
- Selectors can break on any Gemini UI update; re-probe before assuming a bug elsewhere.
