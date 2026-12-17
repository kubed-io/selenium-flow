"""How a secret reaches a field, and why it comes back out nowhere.

Three places apply this rule: saving a flow (`flows.document`), running one
(`flows.engine.resolve_step`), and a single bound write
(`secrets.perform_write`, behind both the MCP tool and the HTTP route).

The rule, in the order it is applied:

* The pair. A secret supplies `text`, so a call that also gives `text` says two
  things, and one that also gives `url` would navigate before it types: the
  leash would be checked against the page being left, and a redirect would
  defeat even checking the URL that was asked for. Navigation is its own call.
* The bind. The secret is lifted out of the arguments, the page the browser is
  on is read, and `secrets.bind`, the only function that returns a value, puts
  it into `text`. The field is then not read back at all.
* After. What an argument's value comes back under is nulled, and every string
  in the result is swept of every spelling the value can take.

Each surface raises its own exception type (`InvalidFlow`, `FlowError`,
`secrets.Refused`, all `ValueError`s and so all 400) in the words it has always
used. The words are published, so they are held here as data.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from . import secrets
from .flows.redact import redacted_fields
from .redaction import Forms, Id, scrub_values, taints

# The argument through which a secret reaches the page. Not a table of tools:
# `write` is the only action with a `secret` parameter, so the tool schemas
# refuse it everywhere else without a second list that could disagree.
SECRET_ARG = "secret"

# The argument a secret supplies.
SUPPLIES = "text"

# Actions that can be told not to read their value back off the page.
READ_BACK_OFF = {"write"}

GIVEN_TWICE = "text is given literally and by a secret — one value, one place"
NOT_BOTH = "pass text or secret, not both"
NAVIGATES = "a step that types a secret may not also navigate"


@dataclass(frozen=True)
class Wording:
    """What one surface says when a call breaks the pair."""

    twice: str
    navigates: str


AT_SAVE = Wording(
    twice=f"{GIVEN_TWICE}. Give the text or the secret, not both",
    navigates=(
        f"{NAVIGATES} — put the url in its own navigate step, so the secret's "
        "allowed sites are checked against the page that receives it"
    ),
)
AT_RUN = Wording(
    twice=GIVEN_TWICE,
    navigates=(
        f"{NAVIGATES} — the secret's allowed sites are checked against the page "
        "the browser is on, and this would type it on a page that was never checked"
    ),
)
DIRECT = Wording(
    twice=NOT_BOTH,
    navigates=(
        "a write that takes its value from a secret may not also navigate: go to "
        "the page first, so the secret's allowed sites are checked against the "
        "page that receives it"
    ),
)


def binds(args: dict) -> bool:
    """Whether ``args`` take a value from a secret."""
    return args.get(SECRET_ARG) is not None


def gives_twice(args: dict, as_written: bool = False) -> bool:
    """Whether ``args`` give the secret's value themselves as well.

    ``as_written`` is for a saved document, held to what it says: a key written
    as null was still written. A call or a run reads null as unset, because the
    MCP tool fills every parameter it was not given with None.
    """
    if as_written:
        return SUPPLIES in args
    return args.get(SUPPLIES) is not None


def navigates(args: dict) -> bool:
    """Whether ``args`` would move the browser before typing."""
    return bool(args.get("url"))


def check_pair(args: dict, say: Wording = AT_RUN) -> list[str]:
    """What is wrong with what ``args`` give beside their secret, in ``say``'s words.

    Empty for a call that binds nothing. The reference itself is shape-checked
    by `secrets.bind`, which every bind goes through.
    """
    if not binds(args):
        return []
    problems = []
    if gives_twice(args):
        problems.append(say.twice)
    if navigates(args):
        problems.append(say.navigates)
    return problems


def receiving(page: dict) -> tuple[str, ...]:
    """What the leash checks for a keystroke on ``page``, each one in turn.

    The top page's url, and the origin of the document the keystroke reaches,
    which in a frame is the frame's: an allowed page can frame anyone, and
    checking the page alone typed into the frame. Both, never the frame
    instead: a tightening, so nothing the top-page check refused can pass. Out
    of a frame the two are the same origin, so the common case refuses nothing
    new. A page with no ``frame_origin`` (a double) is checked by its url.
    """
    top = page.get("url") or ""
    if "frame_origin" in page:
        return (top, page["frame_origin"] or "")
    return (top,)


def bind_into(
    kwargs: dict,
    catalogue,
    page: str | tuple[str, ...] | Callable[[], str | tuple[str, ...]],
    tool: str,
    say: Wording = AT_RUN,
    *,
    workspace: str = "",
) -> tuple[dict, dict[str, Id]]:
    """``kwargs`` with their secret typed into `text`, and which of them are guarded.

    Guarded is the argument that carries the value, with the secret's id
    (`{"text": ("ldap", "password")}`); nothing for a key set `masked: false`.

    ``page`` is where the keystroke lands (`receiving`), or how to ask: a
    callable is read only once the pair has been checked, so a refused call
    costs no WebDriver round trip. Raises `secrets.Refused`, which each surface
    re-raises as its own.

    The secret is looked up in ``workspace``'s view of the catalogue, built
    once for the check and the bind, so both read one snapshot.
    """
    kwargs = dict(kwargs)
    reference = kwargs.pop(SECRET_ARG, None)
    if reference is None:
        return kwargs, {}
    if hasattr(reference, "model_dump"):
        reference = reference.model_dump(exclude_none=True)
    problems = check_pair({**kwargs, SECRET_ARG: reference}, say)
    if problems:
        raise secrets.Refused(problems[0])
    view = None if catalogue is None else catalogue.view(workspace)
    entry = secrets.check(view, reference, tool)  # before the page is read
    here = page() if callable(page) else page
    kwargs[SUPPLIES] = secrets.bind(view, reference, here, tool=tool)
    if tool in READ_BACK_OFF:
        # A bound value is never read back, so there is nothing to redact.
        kwargs["read_back"] = False
    if not secrets.masked(entry, reference["key"]):
        return kwargs, {}
    return kwargs, {SUPPLIES: (reference["name"], reference["key"])}


def forms_of(kwargs: dict, guarded: dict[str, Id]) -> Forms:
    """Every spelling of every guarded value in ``kwargs``, labelled with its secret."""
    forms = Forms()
    for name, ident in guarded.items():
        forms |= Forms.of(kwargs.get(name), ident)
    return forms


def after(result: dict, guarded: dict[str, Id], hidden: Forms) -> dict:
    """``result`` as it may be shown.

    The fields a guarded argument's value comes back under are nulled where
    present, and every string is swept of ``hidden``, however deep it sits and
    whatever it is called: the named-field map is a list somebody has to
    remember to extend.
    """
    nulled = redacted_fields(guarded)
    shown = {k: (None if k in nulled else v) for k, v in result.items()}
    return scrub_values(shown, hidden) if hidden else shown


def safe_url(result: dict, hidden: Forms) -> str | None:
    """The page ``result`` landed on, unless the value reached it.

    A submitting write can land on `?q=<what was typed>`, and the scrubbed form
    of that is a URL that does not exist. Asked of the URL rather than by
    comparing it with its scrubbed form: a secret whose value is the marker
    scrubs to itself, so equality would call the credential URL safe.
    """
    url = result.get("url")
    return None if taints(url, hidden) else url
