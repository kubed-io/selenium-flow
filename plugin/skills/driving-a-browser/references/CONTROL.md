# A person in control

What to do while a person holds your browser. The person's side, the admin
page's Live tab, is in the `using-the-admin-ui` skill, row "A person watching or taking
over a browser in Live".

## When a person takes control

A person can take your browser from the admin's live view, to sign in, solve a
captcha or fix something by hand. While they hold it, every call that would
change the browser is refused with one sentence naming where to wait (over HTTP,
a 409 that names `GET /browser`):

> alex has control of this browser since 14:02 UTC. Read workspace://current/control?wait=60s for the hand-back.

If they have only asked, it reads `alex asked for control of this browser at
14:02 UTC. …` and ends the same way. A person the server has no name for is "a
person". When the refused call named a `session`, the address is that session's:
`session://<name>/control?wait=60s`. Do not retry the refused call or try
another tool: every tool that acts is refused the same way. Read the address.

## Waiting

Read the address the refusal named. A read answers at once when nobody is in
control. While a person has asked or holds, it answers when that changes (they
are granted it, someone joins or leaves, they hand back, withdraw the request or
the browser ends) or when the wait ends, with the value as it then stands. A wait is cut to 30 seconds and still answered, so
while `control` still says a person, read it again.

```json
{"workspace": "w1", "control": {"holder": "person", "state": "held", "who": ["alex"], "since": "2026-12-09T14:02:00Z"}}
```

`holder` is `agent` when no person holds or asked for the browser, and then it is
the whole value. Otherwise `state` is `requested` (the browser is theirs once the
call in flight ends) or `held`. `who` lists the people, `since` is when. It never
holds what they did: that comes in the next result (below). Reading it opens no
browser. Over HTTP the same value is `GET /browser`, and `GET /browser?wait=60s`
waits.

## What the next result says

While control lasts, every successful MCP result carries a `control` field,
`{"state", "who", "since", "hint"}`. A call that fails for another reason carries
the `hint` as text after its error.

| `state` | Means | Do |
|---|---|---|
| `requested` | a person asked while this call ran; the browser is theirs once it ends | read the address in the `hint` |
| `held` | a person has it now; this call was a read, which still answers | read the address in the `hint` before anything that acts |
| `handed_back` | `alex handed back at 14:20 UTC after 6m12s; visited lists the 2 pages they reached, oldest first. Look at the page before carrying on.` Said once, on the first result after they hand back | read it, and look at the page |

Reads still answer: `extract`, `outline`, `screenshot`, `print`,
`network_body`, every resource, the flow library and `keep_file`. A read that
would move the page or the window is refused: a `url` the browser is not on, or a
`screenshot` with `width`, `height` or `full_page`. `execute_script`, `assert`,
`end_browser`, and an `open_session` that opens or replaces a browser, count as
acting. An `open_session` that joins your live browser is not refused: it
changes nothing. Its `url`, if it passes one, navigates, and that is refused.

The hand-back's `control` field holds what needs reading:

| Field | Holds |
|---|---|
| `visited` | every page they reached, oldest first: the last whole, earlier ones as origin, path and hash route; at most 100, with `dropped` counting the rest. Absent when their pages could not be followed |
| `ended` | the browser ended while they had it: call `open_session` |
| `page_error` | stands in for `page` and `outline` when the page could not be read |

Reading `control` does not say the hand-back: the next result does, once. Read
the summary before you carry on. The person may have signed in, moved further on
or gone to another site. If they withdrew before it was granted, the sentence
says `nothing changed`.

A flow stops at a refused step, whatever its `onError` says, and the report's
`control` names the address: read it yourself, then decide from the next
result's summary whether to run the flow again.
