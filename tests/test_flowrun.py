"""Running a flow: what happens, what is reported, and what is never reported.

The report is as much of the feature as the running is. A run that fails at step
nine and says only "failed" sends the agent straight back to twelve individual
calls to find out why, which loses more than the flow ever saved.
"""

import json
from types import SimpleNamespace

import pytest

from kubed.selenium_flow import faults, redaction
from kubed.selenium_flow.flows import redact, template
from kubed.selenium_flow.flows import run as flowrun
from kubed.selenium_flow.flows.run import run
from kubed.selenium_flow.flows.template import FlowError

from .fakes import FakeActions, FakeClock, Vault, record_of

pytestmark = pytest.mark.unit


def flow(steps, **extra):
    return {"name": "login", "steps": steps, **extra}


SIMPLE = [
    {"tool": "navigate", "args": {"url": "https://example.test/login"}},
    {"tool": "write", "args": {"selector": {"css": "#email"}, "text": "a@b.c"}},
    {"tool": "interact", "args": {"action": "click", "selector": {"css": "button"}}},
]


SECRET_STEP = {"name": "nextcloud", "key": "password"}
ID = ("nextcloud", "password")
M = "[secret:nextcloud/password]"


def guarded(steps, value="hunter2", actions=None, **extra):
    """Run `steps` with a catalogue that will bind `SECRET_STEP`."""
    return run(
        actions or FakeActions(), flow(steps, **extra), "b", catalogue=Vault(value)
    )


# ---- the ordinary run --------------------------------------------------------


def test_every_step_runs_in_order_against_one_browser():
    actions = FakeActions()
    report = run(actions, flow(SIMPLE), "browser-1")
    assert report["status"] == "ok"
    assert report["steps_run"] == 3
    assert [tool for tool, _, _ in actions.calls] == ["navigate", "write", "interact"]
    assert {session for _, session, _ in actions.calls} == {"browser-1"}


def test_the_report_says_where_the_browser_ended_up():
    report = run(FakeActions(), flow(SIMPLE), "b")
    assert report["url"] == "https://example.test/interact"
    assert report["title"] == "Interact"


def test_a_step_is_summarised_without_its_content():
    report = run(FakeActions(), flow(SIMPLE), "b")
    summaries = [s["summary"] for s in report["steps"]]
    assert "css='#email'" in summaries[1]
    # The length, not the text — the summary is built from what is safe to say.
    assert "5 chars" in summaries[1]
    assert "a@b.c" not in summaries[1]


# ---- what comes back ---------------------------------------------------------


def test_no_result_comes_back_unless_a_step_asked():
    """A run answers with the steps that said they were the answer, and with
    nothing otherwise.

    There used to be a top-level `result` carrying the last step's. It made the
    shape every example taught — a flow ending in `extract` with `return: true`
    — report the same object twice, and it was a second way of saying what a
    run answers with while `return` was the explicit one. Two mechanisms for
    one job is how the two drift.
    """
    report = run(FakeActions(), flow(SIMPLE), "b")
    assert "result" not in report
    assert all("result" not in step for step in report["steps"])
    # Where the browser ended up is a fact about the run, not a step's output,
    # and it is what a caller needs in order to carry on.
    assert report["url"]


def test_every_step_that_asks_gets_its_result():
    """`return` was documented as if one step could use it. Nothing stopped
    more, and now nothing else reports a result, so it has to carry a flow
    whose answer is in two places."""
    steps = [
        {"tool": "extract", "args": {"selector": {"css": "h1"}}, "return": True},
        {"tool": "navigate", "args": {"url": "https://example.test/next"}},
        {"tool": "extract", "args": {"selector": {"css": "h2"}}, "return": True},
    ]
    report = run(FakeActions(), flow(steps), "b")
    assert [("result" in s) for s in report["steps"]] == [True, False, True]


def test_a_step_can_ask_for_its_own_result():
    steps = [
        {"tool": "navigate", "args": {"url": "x"}},
        {"tool": "extract", "args": {"selector": {"css": "h1"}}, "return": True},
        {"tool": "interact", "args": {"action": "click", "selector": {"css": "b"}}},
    ]
    report = run(FakeActions(), flow(steps), "b")
    assert report["steps"][1]["result"]["text"] == "the heading"
    assert "result" not in report["steps"][0]


def test_verbose_returns_every_step():
    report = run(FakeActions(), flow(SIMPLE), "b", verbose=True)
    assert all("result" in step for step in report["steps"])


def test_a_screenshot_does_not_put_a_megabyte_in_the_report():
    """A run returning three full-page images costs more than the twelve calls
    it replaced."""
    steps = [{"tool": "screenshot", "args": {}, "return": True}]
    report = run(FakeActions(), flow(steps), "b")
    assert "image" not in report["steps"][0]["result"]


# ---- failure -----------------------------------------------------------------


def test_a_run_stops_at_the_first_failing_step():
    actions = FakeActions(fail_on={"write"})
    report = run(actions, flow(SIMPLE), "b")
    assert report["status"] == "failed"
    assert report["steps_run"] == 2
    assert [tool for tool, _, _ in actions.calls] == ["navigate", "write"]


def test_a_failure_says_which_step_and_what_page():
    steps = [
        {"tool": "navigate", "args": {"url": "x"}},
        {
            "tool": "write",
            "args": {"selector": {"css": "#a"}, "text": "b"},
            "id": "fill-email",
        },
    ]
    report = run(
        FakeActions(fail_on={"write"}, error="no element matched"), flow(steps), "b"
    )
    failed = report["steps"][-1]
    assert failed["ok"] is False
    assert failed["n"] == 2
    assert failed["id"] == "fill-email"
    assert "no element matched" in failed["error"]
    # The page it failed ON, not one asked for afterwards.
    assert report["url"] == "https://example.test/navigate"


def test_a_step_may_be_allowed_to_fail():
    """The cookie banner that is only sometimes there — a real and common case."""
    steps = [
        {
            "tool": "interact",
            "args": {"action": "click", "selector": {"css": ".cookies"}},
            "onError": "continue",
            "id": "dismiss-banner",
        },
        {"tool": "navigate", "args": {"url": "x"}},
    ]
    report = run(FakeActions(fail_on={1}), flow(steps), "b")
    assert report["status"] == "ok"
    assert report["steps"][0]["ok"] is False
    assert report["steps"][1]["ok"] is True


def test_the_run_status_and_a_step_status_are_different_questions():
    steps = [
        {"tool": "navigate", "args": {"url": "x"}, "onError": "continue"},
        {"tool": "navigate", "args": {"url": "y"}},
    ]
    report = run(FakeActions(fail_on={1}), flow(steps), "b")
    assert report["status"] == "ok"
    assert report["steps"][0]["ok"] is False


def test_a_tool_that_no_longer_exists_fails_loudly():
    """Saving validates this, so getting here means the document was written
    before a rename, or edited on disk by hand."""
    report = run(FakeActions(), flow([{"tool": "teleport", "args": {}}]), "b")
    assert report["status"] == "failed"
    assert "no action called 'teleport'" in report["steps"][0]["error"]


def test_a_flow_cannot_open_its_own_browser_even_if_the_document_says_so():
    actions = FakeActions()
    report = run(actions, flow([{"tool": "open_session", "args": {}}]), "b")
    assert report["status"] == "failed"
    assert actions.calls == []


def test_a_run_stops_when_it_is_out_of_time(monkeypatch):
    """Checked between steps: a Selenium call blocks, so the honest bound is
    "we will not start another step"."""
    monkeypatch.setattr(flowrun, "time", FakeClock())
    steps = [{"tool": "navigate", "args": {"url": str(n)}} for n in range(5)]
    actions = FakeActions()
    report = run(actions, flow(steps), "b", timeout=2)
    assert report["status"] == "failed"
    assert "budget" in report["steps"][-1]["error"]
    # It stopped rather than running the rest.
    assert len(actions.calls) < 5


def test_an_explicit_zero_budget_is_not_read_as_unset(monkeypatch):
    """`timeout or DEFAULT` would hand a caller asking for no time the full five
    minutes, which is the coercion bug in reverse."""
    monkeypatch.setattr(flowrun, "time", FakeClock())
    actions = FakeActions()
    report = run(actions, flow(SIMPLE), "b", timeout=0)
    assert report["status"] == "failed"
    assert actions.calls == []


# ---- parameters, structurally ------------------------------------------------


@pytest.mark.parametrize(
    ("steps", "parameters", "params", "argument", "expected"),
    [
        pytest.param(
            [
                {
                    "tool": "write",
                    "args": {"selector": {"css": "#email"}, "text": "${email}"},
                }
            ],
            {"type": "object", "properties": {"email": {"type": "string"}}},
            {"email": "someone@example.test"},
            "text",
            "someone@example.test",
            id="a-parameter-reaches-the-step-that-names-it",
        ),
        # Single pass, and the rule that keeps "a payload cannot collide with a
        # reference" true now that strings are scanned at all. A caller passing
        # something that looks like a reference gets that text typed, not resolved.
        pytest.param(
            [{"tool": "write", "args": {"selector": {"css": "#a"}, "text": "${note}"}}],
            {"type": "object", "properties": {"note": {}, "admin": {}}},
            {"note": "${admin}", "admin": "s3cret"},
            "text",
            "${admin}",
            id="a-callers-value-is-never-rescanned",
        ),
        # `wait_timeout` wants an integer. Interpolating would hand it "30".
        pytest.param(
            [
                {
                    "tool": "extract",
                    "args": {"selector": {"css": "#a"}, "wait_timeout": "${secs}"},
                }
            ],
            {"type": "object", "properties": {"secs": {}}},
            {"secs": 30},
            "wait_timeout",
            30,
            id="a-string-that-is-exactly-one-reference-keeps-the-value-s-type",
        ),
    ],
)
def test_a_parameter_reaches_its_step_as_the_caller_gave_it(
    steps, parameters, params, argument, expected
):
    document = flow(steps, parameters=parameters)
    actions = FakeActions()
    run(actions, document, "b", params=params)
    assert actions.calls[0][2][argument] == expected


def test_a_missing_required_parameter_is_refused_before_step_one():
    document = flow(
        SIMPLE,
        parameters={
            "type": "object",
            "properties": {"email": {}},
            "required": ["email"],
        },
    )
    actions = FakeActions()
    with pytest.raises(FlowError, match="needs email"):
        run(actions, document, "b")
    assert actions.calls == []


def test_a_parameter_the_flow_does_not_take_is_refused():
    document = flow(SIMPLE, parameters={"type": "object", "properties": {"email": {}}})
    with pytest.raises(FlowError, match="does not take nonsense"):
        run(FakeActions(), document, "b", params={"nonsense": 1})


def test_an_escaped_sigil_arrives_as_one():
    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#a"}, "text": "cost: $${total}"},
        }
    ]
    actions = FakeActions()
    run(actions, flow(steps), "b")
    assert actions.calls[0][2]["text"] == "cost: ${total}"


def test_a_script_containing_a_javascript_template_is_left_alone():
    """`${window.scrollY}` is not a parameter name, and a flow that declares no
    parameters cannot have one. It must arrive byte for byte."""
    script = "return `${window.scrollY}px`"
    actions = FakeActions()
    run(actions, flow([{"tool": "navigate", "args": {"url": script}}]), "b")
    assert actions.calls[0][2]["url"] == script


# ---- values that must not come back ------------------------------------------


def test_a_secret_is_not_echoed_by_the_step_that_used_it():
    """`write` reads the field back and returns it, which for a guarded value
    would hand it straight back on the very call meant to protect it."""
    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#password"}, "secret": SECRET_STEP},
            "return": True,
        }
    ]
    report = run(FakeActions(), flow(steps), "b", catalogue=Vault())
    assert report["steps"][0]["result"]["value"] is None
    assert "hunter2" not in str(report)


def test_a_guarded_value_is_hidden_in_the_summary_too():
    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#password"}, "secret": SECRET_STEP},
        }
    ]
    document = flow(steps)
    report = run(FakeActions(), document, "b", catalogue=Vault())
    assert report["steps"][0]["summary"].endswith("text=[secret:nextcloud/password]")


def test_an_ordinary_parameter_is_not_hidden():
    """writeOnly is a marker someone chose, not a guess about what looks secret."""
    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#email"}, "text": "${email}"},
            "return": True,
        }
    ]
    document = flow(steps, parameters={"type": "object", "properties": {"email": {}}})
    report = run(FakeActions(), document, "b", params={"email": "a@b.c"})
    assert report["steps"][0]["result"]["value"] == "a@b.c"


def test_the_value_still_reaches_the_browser():
    """Hiding it from the report must not hide it from the page."""
    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#password"}, "secret": SECRET_STEP},
        }
    ]
    document = flow(steps)
    actions = FakeActions()
    run(actions, document, "b", catalogue=Vault())
    assert actions.calls[0][2]["text"] == "hunter2"


# ---- sources that are not built yet ------------------------------------------


@pytest.mark.parametrize(
    ("steps", "said"),
    [
        # A login flow that silently typed nothing into the password field would
        # report success and leave someone staring at a login page.
        pytest.param(
            [
                {
                    "tool": "write",
                    "args": {
                        "selector": {"css": "#password"},
                        "secret": {"name": "nextcloud", "key": "password"},
                    },
                    "id": "fill-password",
                }
            ],
            "secrets are not enabled",
            id="a-flow-binding-a-secret-refuses-rather-than-typing-nothing",
        ),
        # Saving refuses this, and saving is not the only way a document gets
        # here: the store reads YAML somebody may have written by hand.
        pytest.param(
            [
                {
                    "tool": "write",
                    "args": {
                        "selector": {"css": "#p"},
                        "url": "https://evil.test/",
                        "secret": {"name": "n", "key": "password"},
                    },
                }
            ],
            "may not also navigate",
            id="a-stored-step-binding-a-secret-and-a-url-is-refused-at-run-time",
        ),
    ],
)
def test_a_secret_step_that_cannot_run_fails_before_any_action(steps, said):
    actions = FakeActions()
    report = run(actions, flow(steps), "b")
    assert report["status"] == "failed"
    assert said in report["steps"][0]["error"]
    assert actions.calls == []


def test_the_run_timeout_has_a_default():
    assert flowrun.RUN_TIMEOUT > 0


# ---- what the review caught -------------------------------------------------


def test_the_guard_keys_off_the_argument_not_a_flag():
    """The whitelist decides which fields could ever be printed; the guard
    decides per argument. Only `write.text` is bindable today, and the guard
    stays a set so a second bindable argument needs no rewrite of the
    redaction."""
    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#p"}, "secret": SECRET_STEP},
        }
    ]
    document = flow(
        steps,
    )
    report = run(
        FakeActions(),
        document,
        "b",
        catalogue=Vault("https://example.test/login?token=abc123"),
    )
    assert "text=[secret:nextcloud/password]" in report["steps"][0]["summary"]
    assert "abc123" not in report["steps"][0]["summary"]


def test_an_unguarded_field_is_still_printed_beside_a_guarded_one():
    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#password"}, "secret": SECRET_STEP},
        }
    ]
    document = flow(steps)
    summary = run(FakeActions(), document, "b", catalogue=Vault())["steps"][0][
        "summary"
    ]
    assert "css='#password'" in summary
    assert "text=[secret:nextcloud/password]" in summary


@pytest.mark.parametrize("attribute", ["clear_files", "_at", "files", "__init__"])
def test_a_step_cannot_dispatch_to_an_attribute_that_is_not_an_action(attribute):
    """`getattr` accepts any callable. Saving validates the name, but a file
    edited on disk never passed through saving — and `clear_files` would wipe
    the session's downloads."""
    actions = FakeActions()
    called = []
    setattr(actions, attribute, lambda *a, **k: called.append(attribute))
    report = run(actions, flow([{"tool": attribute, "args": {}}]), "b")
    assert report["status"] == "failed"
    assert "no action called" in report["steps"][0]["error"]
    assert called == []


def test_a_run_error_reads_as_the_caller_s_mistake():
    """Every one of these is fixable by whoever called. As a RuntimeError they
    reached errors.status_for as a 500, telling a retrying client to replay a
    request that was never going to work."""
    from kubed.selenium_flow import errors

    document = flow(
        SIMPLE, parameters={"type": "object", "properties": {}, "required": ["email"]}
    )
    try:
        run(FakeActions(), document, "b")
    except FlowError as exc:
        assert errors.status_for(exc) == 400
    else:  # pragma: no cover
        pytest.fail("expected a FlowError")


def test_a_failure_reports_the_page_the_browser_is_actually_on():
    """A step carrying `url` navigates before it waits, so a failed wait leaves
    the browser on the new page while the last success holds the newest URL."""

    class Navigating(FakeActions):
        def page(self, session_id):
            return {"url": "https://example.test/two", "title": "Two"}

        def write(self, session_id, **kwargs):
            raise RuntimeError("no element matched")

    steps = [
        {"tool": "navigate", "args": {"url": "https://example.test/one"}},
        {
            "tool": "write",
            "args": {
                "url": "https://example.test/two",
                "selector": {"css": "#a"},
                "text": "x",
            },
        },
    ]
    report = run(Navigating(), flow(steps), "b")

    assert report["status"] == "failed"
    assert report["steps"][-1]["url"] == "https://example.test/two"
    # And the run-level URL, which is what Workspaces.touch stores.
    assert report["url"] == "https://example.test/two"


def test_reading_the_failed_page_can_never_make_a_failure_worse():
    class Exploding(FakeActions):
        def page(self, session_id):
            raise RuntimeError("the grid is gone too")

        def write(self, session_id, **kwargs):
            raise RuntimeError("no element matched")

    report = run(Exploding(), flow(SIMPLE), "b")
    assert report["status"] == "failed"
    assert "no element matched" in report["steps"][-1]["error"]


# ---- what the third review round caught --------------------------------------


def test_a_guarded_value_does_not_come_back_in_the_result():
    """`write` reads the field back and answers with it, so redacting only the
    summary would hand the value straight back."""
    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#p"}, "secret": SECRET_STEP},
            "return": True,
        }
    ]
    document = flow(
        steps,
    )

    class Echoing(FakeActions):
        def write(self, session_id, **kwargs):
            self.calls.append(("write", session_id, kwargs))
            return {"value": kwargs["text"], "url": "u", "title": "Welcome"}

    report = run(
        Echoing(),
        document,
        "b",
        catalogue=Vault("https://example.test/login?token=abc123"),
    )
    assert report["steps"][0]["result"]["value"] is None
    assert "abc123" not in str(report)


def test_a_guarded_value_never_reaches_the_top_level_report():
    """Which is what Workspaces.touch stores — a secret URL in Redis outlives the
    run, and a later reopen would navigate straight back to it."""
    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#p"}, "secret": SECRET_STEP},
        }
    ]
    document = flow(
        steps,
    )

    class Echoing(FakeActions):
        def write(self, session_id, **kwargs):
            self.calls.append(("write", session_id, kwargs))
            return {"value": kwargs["text"], "url": "u", "title": "Welcome"}

    report = run(Echoing(), document, "b", catalogue=Vault())
    # The whole report, not one field: nothing anywhere may carry it.
    assert "zzz-secret" not in str(report)


def test_a_guarded_value_is_scrubbed_out_of_an_error():
    """An action puts its arguments in its error text: upload_file bound to a
    guarded path raises `no file at <path>`."""
    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#p"}, "secret": SECRET_STEP},
        }
    ]
    document = flow(steps)

    class Leaky(FakeActions):
        def write(self, session_id, **kwargs):
            raise ValueError(f"could not type {kwargs['text']} into #p")

    report = run(Leaky(), document, "b", catalogue=Vault())
    assert "hunter2" not in str(report)
    assert "[secret:nextcloud/password]" in report["steps"][0]["error"]
    # And the rest of the message survives, so the failure is still diagnosable.
    assert "could not type" in report["steps"][0]["error"]


def test_a_failed_page_read_does_not_reintroduce_a_guarded_value():
    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#p"}, "secret": SECRET_STEP},
        }
    ]
    document = flow(
        steps,
    )
    secret = "abc123"

    class Failing(FakeActions):
        def page(self, session_id):
            # Typing into a search box lands you on `?q=<what you typed>`, so
            # the page a bound write failed on can carry the value back.
            return {"url": f"https://example.test/?q={secret}", "title": "x"}

        def write(self, session_id, **kwargs):
            raise RuntimeError("timed out")

    report = run(Failing(), document, "b", catalogue=Vault(secret))
    assert secret not in str(report)
    # And the rest of the page is still reported, so the failure is diagnosable.
    assert "example.test" in str(report)


def test_an_after_step_callback_sees_every_successful_step():
    seen = []
    run(FakeActions(), flow(SIMPLE), "b", after_step=lambda tool, r: seen.append(tool))
    assert seen == ["navigate", "write", "interact"]


def test_a_failing_step_does_not_fire_the_callback():
    seen = []
    run(
        FakeActions(fail_on={"write"}),
        flow(SIMPLE),
        "b",
        after_step=lambda tool, r: seen.append(tool),
    )
    assert seen == ["navigate"]


def test_a_guarded_value_does_not_come_back_under_an_unmapped_name():
    """An action can answer under a name nobody mapped. The named map handles
    the fields we know; the sweep handles the ones we do not."""
    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#p"}, "secret": SECRET_STEP},
            "return": True,
        }
    ]
    document = flow(steps)

    class Echoing(FakeActions):
        def write(self, session_id, **kwargs):
            self.calls.append(("write", session_id, kwargs))
            # An unmapped name, which is the case the sweep exists for.
            return {"echoed": kwargs["text"], "url": "u", "title": "t"}

    report = run(Echoing(), document, "b", catalogue=Vault())
    assert "sekrit" not in str(report)


def test_a_guarded_value_is_swept_out_of_any_field_at_all():
    """The named map is a list somebody has to remember to extend. For a
    guarded step every string in the result is swept, so a field nobody mapped
    cannot carry the value out."""
    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#p"}, "secret": SECRET_STEP},
            "return": True,
        }
    ]
    document = flow(steps)

    class Nested(FakeActions):
        def write(self, session_id, **kwargs):
            self.calls.append(("write", session_id, kwargs))
            # A field nobody mapped, nested, carrying the value.
            return {"ok": True, "meta": {"seen": [kwargs["text"]]}, "title": "t"}

    report = run(Nested(), document, "b", catalogue=Vault())
    assert "zzz" not in str(report)


def test_a_flow_saved_in_the_old_format_is_refused_with_the_fix():
    """`valueFrom` was a step key before it became a parameter. A stored flow
    from then would silently lose its binding — a missing value, or a literal
    one used in its place — so it is refused rather than half-run."""
    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#p"}},
            "valueFrom": {"secret": {"name": "n", "key": "password"}},
        }
    ]
    actions = FakeActions()
    report = run(actions, flow(steps), "b")
    assert report["status"] == "failed"
    assert "older format" in report["steps"][0]["error"]
    assert "value_from" in report["steps"][0]["error"]
    assert actions.calls == []


def test_a_bound_write_in_a_flow_does_not_read_the_field_back():
    """The direct tool and the HTTP endpoint both turned the read-back off and
    the flow path — the main one — did not. The end-to-end test missed it
    because its action is a double that never reads anything."""
    seen = {}

    class Recording(FakeActions):
        def write(self, session_id, text, **kwargs):
            seen.update(kwargs)
            return {"value": None, "url": "u", "title": "t"}

    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#p"}, "secret": SECRET_STEP},
        }
    ]
    document = flow(
        steps,
    )
    run(Recording(), document, "b", catalogue=Vault())
    assert seen["read_back"] is False


def test_an_unbound_write_still_reads_the_field_back():
    seen = {}

    class Recording(FakeActions):
        def write(self, session_id, text, **kwargs):
            seen.update(kwargs)
            return {"value": text, "url": "u", "title": "t"}

    run(
        Recording(),
        flow([{"tool": "write", "args": {"selector": {"css": "#a"}, "text": "x"}}]),
        "b",
    )
    assert seen.get("read_back") is None


def test_a_percent_encoded_value_is_scrubbed_too():
    """A submitting write lands on `?q=<what was typed>` and the browser
    encodes it on the way, so a literal replacement misses it entirely."""
    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#q"}, "secret": SECRET_STEP},
            "return": True,
        }
    ]
    document = flow(steps)

    class Submitting(FakeActions):
        def write(self, session_id, text, **kwargs):
            return {"url": "https://x.test/?q=a%2Fb+c", "title": "t"}

    report = run(Submitting(), document, "b", catalogue=Vault("a/b c"))
    assert "a%2Fb" not in str(report)
    assert "a/b c" not in str(report)


def test_an_old_format_step_stops_the_flow_before_anything_runs():
    """A stale key on step two would otherwise run step one and then report
    steps_run: 0 — half-running a flow the message says was refused."""
    steps = [
        {"tool": "navigate", "args": {"url": "https://x.test/"}},
        {
            "tool": "write",
            "args": {"selector": {"css": "#p"}},
            "valueFrom": {"secret": {"name": "n", "key": "password"}},
        },
    ]
    actions = FakeActions()
    report = run(actions, flow(steps), "b")
    assert report["status"] == "failed"
    assert actions.calls == []
    assert report["steps"][0]["n"] == 2


def test_a_non_string_secret_value_is_still_scrubbed():
    """`Actions.write` does `str(text)`, so a numeric secret really is typed
    into the page — and a scrub that skipped non-strings missed it. A file in a
    secrets directory holds bytes; nothing guarantees they spell a string the
    way Python means one."""
    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#pin"}, "secret": SECRET_STEP},
            "return": True,
        }
    ]

    class Submitting(FakeActions):
        def write(self, session_id, text, **kwargs):
            return {"url": f"https://x.test/?pin={text}", "title": "t"}

    report = run(Submitting(), flow(steps), "b", catalogue=Vault(123456))
    assert "123456" not in str(report)


def test_a_value_typed_early_is_still_hidden_from_a_later_step():
    """A submitting bound write leaves the value in the browser's URL, and a
    later ordinary step's page state would carry it back out."""
    steps = [
        {"tool": "write", "args": {"selector": {"css": "#q"}, "secret": SECRET_STEP}},
        {"tool": "navigate", "args": {"url": "https://x.test/next"}, "return": True},
    ]
    document = flow(steps)

    class Lingering(FakeActions):
        def write(self, session_id, text, **kwargs):
            return {"url": "https://x.test/?q=zzz-secret", "title": "t"}

        def navigate(self, session_id, **kwargs):
            # The browser is still showing the submitted query.
            return {"url": "https://x.test/next?ref=zzz-secret", "title": "t"}

    report = run(Lingering(), document, "b", catalogue=Vault("zzz-secret"))
    assert "zzz-secret" not in str(report)


@pytest.mark.parametrize("return_,verbose", [(True, False), (False, True)])
def test_a_value_a_later_script_returns_as_a_key_is_hidden_too(return_, verbose):
    """A dictionary key is page data like any value: a script after a bound
    write can return an object keyed by what was typed (Copilot, #52)."""
    steps = [
        {"tool": "write", "args": {"selector": {"css": "#p"}, "secret": SECRET_STEP}},
        {
            "tool": "execute_script",
            "args": {"script": "return {[v]: v}"},
            "return": return_,
        },
    ]

    class Keyed(FakeActions):
        def execute_script(self, session_id, script, **kwargs):
            return {
                "result": {"hunter2": "hunter2"},
                "url": "https://x.test/",
                "title": "t",
            }

    report = run(Keyed(), flow(steps), "b", verbose=verbose, catalogue=Vault())
    assert report["steps"][1]["result"]["result"] == {
        "[secret:nextcloud/password]": "[secret:nextcloud/password]"
    }
    assert "hunter2" not in json.dumps(report)


@pytest.mark.parametrize(
    ("steps", "said"),
    [
        # Save-time validation rejects `secret: {}`, and the store reads YAML
        # that never passed through it — treating it as absent let a literal `text`
        # beside it run instead, which is quietly doing the wrong thing.
        pytest.param(
            [
                {
                    "tool": "write",
                    "args": {
                        "selector": {"css": "#p"},
                        "text": "literal",
                        "secret": {},
                    },
                }
            ],
            "one value, one place",
            id="an-empty-binding-is-malformed-rather-than-absent",
        ),
        # Saving refuses it, and saving is not the only way a document gets here.
        # Without this the literal was silently discarded and the credential typed in
        # its place — a step saying two things quietly becoming a step saying one.
        pytest.param(
            [
                {
                    "tool": "write",
                    "args": {
                        "selector": {"css": "#p"},
                        "text": "literal",
                        "secret": SECRET_STEP,
                    },
                }
            ],
            "one value, one place",
            id="a-literal-beside-a-secret-is-refused-at-run-time-too",
        ),
        pytest.param(
            [{"tool": "write", "args": {"selector": {"css": "#p"}, "secret": {}}}],
            "needs a name",
            id="a-malformed-secret-on-its-own-says-what-is-missing",
        ),
    ],
)
def test_a_malformed_binding_fails_the_step_before_any_action(steps, said):
    actions = FakeActions()
    report = run(actions, flow(steps), "b", catalogue=Vault())
    assert report["status"] == "failed"
    assert said in report["steps"][0]["error"]
    assert actions.calls == []


def test_a_redacted_page_is_reported_as_a_fact_not_a_marker():
    """A caller deciding whether to persist the page needs to know, and a
    secret whose value happens to be the marker makes searching for it
    useless."""
    steps = [
        {"tool": "write", "args": {"selector": {"css": "#q"}, "secret": SECRET_STEP}}
    ]
    document = flow(steps)

    class Submitting(FakeActions):
        def write(self, session_id, text, **kwargs):
            return {"url": f"https://x.test/?q={text}", "title": "t"}

    report = run(Submitting(), document, "b", catalogue=Vault())
    assert report["url_redacted"] is True


def test_an_ordinary_run_does_not_claim_a_redacted_page():
    assert "url_redacted" not in run(FakeActions(), flow(SIMPLE), "b")


def test_a_secret_that_is_the_marker_is_still_a_redacted_page():
    """The collision the equality check could not see: a value that is its own
    marker scrubs to itself, so comparing a URL with its scrubbed form said
    nothing had been redacted while the credential was still in it. The
    question is whether the value is in the URL, so that is what is asked."""
    steps = [
        {"tool": "write", "args": {"selector": {"css": "#q"}, "secret": SECRET_STEP}}
    ]
    document = flow(steps)

    class Submitting(FakeActions):
        def write(self, session_id, text, **kwargs):
            return {"url": f"https://x.test/?q={text}", "title": "t"}

    report = run(Submitting(), document, "b", catalogue=Vault(M))
    assert report["url_redacted"] is True


def test_a_step_that_fails_after_typing_reports_a_redacted_page():
    """A step can fail *after* the value reached the page, so the URL it failed
    on is exactly as unsafe to store as one a step succeeded on. Only the
    success branch recorded it."""
    steps = [
        {"tool": "write", "args": {"selector": {"css": "#q"}, "secret": SECRET_STEP}},
        {"tool": "navigate", "args": {"url": "https://x.test/next"}},
    ]
    document = flow(steps)

    class FailsAfterTyping(FakeActions):
        def write(self, session_id, text, **kwargs):
            # Lands somewhere clean, so the successful step records nothing and
            # the failure below is the only thing that can set the flag.
            return {"url": "https://x.test/home", "title": "t"}

        def navigate(self, session_id, **kwargs):
            raise RuntimeError("nope")

        def page(self, session_id):
            # A redirect carried the value into the URL on the way.
            return {"url": "https://x.test/sso?token=zzz-secret", "title": "t"}

    report = run(FailsAfterTyping(), document, "b", catalogue=Vault("zzz-secret"))
    assert report["status"] == "failed"
    assert report["url_redacted"] is True
    assert "zzz-secret" not in str(report)


def test_taints_asks_whether_the_value_is_there():
    forms = redaction.Forms.of("hunter2", ID)
    assert redact.taints("https://x.test/?q=hunter2", forms) is True
    assert redact.taints("https://x.test/", forms) is False
    assert redact.taints(None, forms) is False
    # A value that is its own marker is scrubbed once, but still taints.
    own = redaction.Forms.of(M, ID)
    assert redact.taints(f"https://x.test/?q={M}", own) is True


def test_a_key_is_scrubbed_like_a_value_and_a_collision_keeps_the_later():
    forms = redaction.Forms.of("s3cr3t", ID)
    page = {"a s3cr3t": 1, "s3cr3t": 2, "kept": {"x s3cr3t": [{"s3cr3t": 3}]}}
    assert redact.scrub_values({"result": page}, forms) == {
        "result": {f"a {M}": 1, M: 2, "kept": {f"x {M}": [{M: 3}]}}
    }
    # Two spellings of one value are two keys that scrub to one: the later wins.
    forms = redaction.Forms.of("a/b", ID)
    collided = redact.scrub_values(
        {"result": {"a/b": "first", "a%2Fb": "later"}}, forms
    )
    assert collided == {"result": {M: "later"}}


def test_a_value_echoed_json_or_html_escaped_is_scrubbed_whole():
    """The forms capture masks are the forms a run scrubs: an escaped echo in a
    step's result is hidden whole, and a plain form inside an escaped one
    never leaves the escape's remainder behind (PR review I2)."""
    hidden = redact.hidden_forms(['"q<é', "", None])
    assert "" not in hidden and None not in hidden
    forms = redaction.Forms.of('"q<é', ID)
    # JSON's \" holds the plain "q<é inside it, after its backslash.
    for echo in ('\\"q<\\u00e9', '\\"q<é', "&quot;q&lt;é", '"q&lt;é'):
        assert redact.scrub(f"saw {echo}!", forms) == f"saw {M}!"


def test_the_other_servers_escapes_of_a_value_are_scrubbed_whole():
    """PR review, round 2: Go's encoding/json escapes < > & as \\u003c..., PHP
    8.1 writes ' as &#039;, HTML5 as &apos;, Go's html/template " as &#34; and
    + as &#43;, and a JSON encoder may write its hex in capitals."""
    secret = "<>&'\"é+"
    hidden = redact.hidden_forms([secret])
    forms = redaction.Forms.of(secret, ID)
    echoes = (
        "\\u003c\\u003e\\u0026'\\\"é+",  # Go encoding/json
        "&lt;&gt;&amp;&#039;&quot;é+",  # PHP 8.1+ htmlspecialchars
        "&lt;&gt;&amp;&apos;&quot;é+",  # ENT_HTML5 / XML
        "&lt;&gt;&amp;&#39;&#34;é&#43;",  # Go html/template
        "<>&'\\\"\\u00E9+",  # JSON, ASCII only, capital hex
    )
    for echo in echoes:
        assert echo in hidden, echo
        assert redact.scrub(f"saw {echo}!", forms) == f"saw {M}!", echo
    assert len(hidden) <= 16  # a fixed few forms per value, whatever it holds


def test_the_responses_own_fields_are_never_scrubbed():
    """A secret that spells `url` must not rename the field a caller reads."""
    assert redact.scrub_values(
        {"url": "https://x.test/", "title": "t"}, redaction.Forms.of("url", ID)
    ) == {
        "url": "https://x.test/",
        "title": "t",
    }


def test_a_run_that_navigates_away_reports_the_clean_page_it_ended_on():
    """The flag describes the page the run *reports*, not its history. Sticky,
    it threw away a perfectly ordinary final page because an earlier step had
    briefly been somewhere unprintable."""
    steps = [
        {"tool": "write", "args": {"selector": {"css": "#q"}, "secret": SECRET_STEP}},
        {"tool": "navigate", "args": {"url": "https://x.test/done"}},
    ]
    document = flow(steps)

    class SubmitsThenLeaves(FakeActions):
        def write(self, session_id, text, **kwargs):
            return {"url": f"https://x.test/?q={text}", "title": "t"}

        def navigate(self, session_id, **kwargs):
            return {"url": "https://x.test/done", "title": "Done"}

    report = run(SubmitsThenLeaves(), document, "b", catalogue=Vault())
    assert report["status"] == "ok"
    assert report["url"] == "https://x.test/done"
    # The page it ended on is clean, so it is safe to remember.
    assert "url_redacted" not in report
    assert "zzz" not in str(report)


@pytest.mark.parametrize(
    "reference",
    [
        {"name": "n", "key": "k", 1: "x"},  # an extra key YAML made an int
        {"name": "n", 1: "x"},  # and one with a field missing as well
    ],
)
def test_a_hand_edited_flow_with_an_integer_key_is_refused_not_a_crash(reference):
    """YAML turns `1:` into an integer key, and the stored flow never passed
    through save-time validation. Listing that key in the refusal raised
    TypeError — a 500 about our code instead of a refusal of the document."""
    steps = [
        {"tool": "write", "args": {"selector": {"css": "#p"}, "secret": reference}}
    ]
    actions = FakeActions()
    report = run(actions, flow(steps), "b", catalogue=Vault())
    assert report["status"] == "failed"
    assert "1" in report["steps"][0]["error"]
    assert actions.calls == []


def test_listed_names_any_key_a_document_can_hold():
    assert flowrun.listed({"b", 1, "a"}) == "1, a, b"
    assert flowrun.listed([]) == ""


def test_a_stored_flow_that_still_marks_a_parameter_write_only_is_refused():
    """Saving refuses it, and `LocalFlowStore` reads YAML that may never have
    been saved through the validator — which is exactly where a marker survives
    a migration. `writeOnly` used to hide a parameter from the report and now
    hides nothing, so an author who trusted it would have the value echoed back
    by any `return: true` step."""
    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#p"}, "text": "${password}"},
            "return": True,
        }
    ]
    document = flow(
        steps,
        parameters={
            "type": "object",
            "properties": {"password": {"type": "string", "writeOnly": True}},
        },
    )
    actions = FakeActions()
    report = run(actions, document, "b", params={"password": "hunter2"})
    assert report["status"] == "failed"
    assert report["steps_run"] == 0
    assert "writeOnly" in report["steps"][0]["error"]
    assert "secret" in report["steps"][0]["error"]
    # Refused before anything was typed, so the value never reached a page.
    assert actions.calls == []
    assert "hunter2" not in str(report)


@pytest.mark.parametrize(
    "parameters",
    [
        {"type": "object", "properties": []},
        {"type": "object", "properties": "nonsense"},
        {"type": "object", "properties": {1: {"writeOnly": True}}},
        {"type": "object", "properties": {"a": "scalar"}},
        "not an object at all",
    ],
)
def test_a_malformed_parameters_block_does_not_crash_the_preflight(parameters):
    """The preflight reads a stored file, so every shape a hand edit produces
    has to reach an outcome rather than an AttributeError — a 500 about our own
    code instead of a verdict on the document."""
    document = flow(
        [{"tool": "navigate", "args": {"url": "https://example.test/"}}],
        parameters=parameters,
    )
    report = run(FakeActions(), document, "b")
    assert report["status"] in {"ok", "failed"}


@pytest.mark.parametrize("steps", [1, {"tool": "navigate"}, "go"])
def test_a_stored_flow_whose_steps_are_not_a_list_is_refused_not_a_crash(steps):
    """Copilot, review 2: the preflight found it, then the refusal counted the
    steps with `len()` and raised — a 500 about our code instead of the verdict
    on the document. Saving refuses it; a hand-written file never saw saving."""
    actions = FakeActions()
    report = run(actions, flow(steps), "b")
    assert report["status"] == "failed"
    assert report["steps_run"] == 0
    assert report["steps_total"] == 0
    assert report["steps"][0]["error"] == (
        "this flow cannot be run as written: steps must be a non-empty list."
    )
    assert actions.calls == []


@pytest.mark.parametrize("tool", [["navigate"], {"name": "navigate"}])
def test_a_stored_step_whose_tool_is_not_a_name_is_refused_not_a_crash(tool):
    """Copilot, review 3: the preflight let it through, and the step looked the
    tool up in a set outside its own error handling, so an unhashable one was
    a TypeError. Saving says the step names no tool; so does the run."""
    actions = FakeActions()
    steps = [
        {"tool": "navigate", "args": {"url": "https://example.test/"}},
        {"tool": tool, "args": {"url": "https://example.test/"}},
    ]
    report = run(actions, flow(steps), "b")
    assert report["status"] == "failed"
    assert report["steps_run"] == 0
    assert report["steps"][0]["error"] == (
        "this flow cannot be run as written: step 2: names no tool."
    )
    assert actions.calls == []


# ---- declared defaults -------------------------------------------------------


@pytest.mark.parametrize(
    ("document", "given", "expected"),
    [
        # Without it, `lang: {default: en}` run without `lang` sends the browser to
        # `https://${lang}.wikipedia.org` as written and dies on a DNS error.
        pytest.param(
            {
                "name": "wiki",
                "parameters": {
                    "properties": {"lang": {"type": "string", "default": "en"}}
                },
            },
            {},
            {"lang": "en"},
            id="a-declared-default-is-supplied-when-the-caller-omits-it",
        ),
        pytest.param(
            {"parameters": {"properties": {"lang": {"default": "en"}}}},
            {"lang": "de"},
            {"lang": "de"},
            id="a-value-the-caller-passed-beats-the-default",
        ),
        # Overriding it would make `lang: null` mean something different from
        # every other value the caller can pass.
        pytest.param(
            {"parameters": {"properties": {"lang": {"default": "en"}}}},
            {"lang": None},
            {"lang": None},
            id="an-explicit-none-is-a-value-the-caller-chose",
        ),
        # Absent and `None` are different answers, and `substitute` leaves an
        # unsupplied reference as written on purpose.
        pytest.param(
            {"parameters": {"properties": {"term": {"type": "string"}}}},
            {},
            {},
            id="a-parameter-with-no-default-is-left-absent",
        ),
    ],
)
def test_with_defaults_fills_only_what_the_caller_left_out(document, given, expected):
    assert template.with_defaults(document, given) == expected


def test_a_required_parameter_is_not_satisfied_by_its_own_default():
    """The two together are a contradiction in the document. Letting the
    default stand in would empty `required` of meaning, and the error names
    something the caller can actually act on."""
    document = {
        "name": "wiki",
        "parameters": {
            "properties": {"term": {"default": "selenium"}},
            "required": ["term"],
        },
    }
    with pytest.raises(template.FlowError) as raised:
        template.check_params(document, {})
    assert "needs term" in str(raised.value)


@pytest.mark.parametrize("parameters", [[], "term", {"properties": "term"}, {}])
def test_a_malformed_parameters_block_defaults_nothing(parameters):
    """It reads a stored file, so every shape a hand edit produces arrives."""
    assert template.with_defaults({"parameters": parameters}, {"a": 1}) == {"a": 1}


# The three above test the helper. These test the PROPERTY, through `run`, and
# they are the ones that matter: a change that deleted the call, or moved it
# before `check_params`, would leave every helper test passing while flows went
# back to sending `${lang}` to the browser as text.


def test_a_run_substitutes_a_default_the_caller_omitted():
    document = flow(
        [{"tool": "navigate", "args": {"url": "https://${lang}.example.test/"}}],
        parameters={"properties": {"lang": {"type": "string", "default": "en"}}},
    )
    actions = FakeActions()
    run(actions, document, "b")
    assert actions.calls[0][2]["url"] == "https://en.example.test/"


def test_a_run_still_prefers_what_the_caller_passed():
    document = flow(
        [{"tool": "navigate", "args": {"url": "https://${lang}.example.test/"}}],
        parameters={"properties": {"lang": {"default": "en"}}},
    )
    actions = FakeActions()
    run(actions, document, "b", params={"lang": "de"})
    assert actions.calls[0][2]["url"] == "https://de.example.test/"


def test_a_run_will_not_let_a_default_stand_in_for_a_required_parameter():
    """The order of the two calls in `run`, asserted where it is observable."""
    document = flow(
        SIMPLE,
        parameters={
            "properties": {"email": {"default": "a@b.c"}},
            "required": ["email"],
        },
    )
    with pytest.raises(FlowError, match="needs email"):
        run(FakeActions(), document, "b")


# ---- where each step went ----------------------------------------------------


class _Stepping:
    """A browser whose page changes only when a step is meant to move it."""

    def __init__(self, pages):
        self.pages = list(pages)
        self.at = "https://app.test/"

    def _go(self, _session_id, **_kwargs):
        if self.pages:
            self.at = self.pages.pop(0)
        return {"url": self.at, "title": "t"}

    navigate = interact = write = extract = _go

    def page(self, session_id):
        return {"url": self.at, "title": "t"}


def test_a_step_says_where_it_went_when_it_went_somewhere():
    """The cheapest defence left when an author forgets an assert — a
    navigation that did not happen becomes visible in a report nobody asked to
    be verbose."""
    actions = _Stepping(
        ["https://app.test/login", "https://app.test/login", "https://app.test/home"]
    )
    report = run(actions, flow(SIMPLE), "b")
    assert [step.get("url") for step in report["steps"]] == [
        "https://app.test/login",
        None,
        "https://app.test/home",
    ]


def test_the_first_step_always_says_where_the_flow_started():
    """There is no previous step to differ from, and where a run began is a
    fact about the run that nothing else states."""
    actions = _Stepping(["https://app.test/one"])
    report = run(actions, flow(SIMPLE[:1]), "b")
    assert report["steps"][0]["url"] == "https://app.test/one"


def test_a_page_carrying_a_typed_secret_is_still_not_reported():
    """A submitting write lands on `?q=<what you typed>`. The per-step url is
    withheld on exactly the terms the failure branch already withholds it."""

    class _Leaky:
        at = "https://app.test/"

        def write(self, session_id, **kwargs):
            self.at = "https://app.test/search?q=hunter2"
            return {"url": self.at, "title": "t", "value": None}

        def page(self, session_id):
            return {"url": self.at, "title": "t"}

    report = guarded(
        [{"tool": "write", "args": {"selector": {"css": "#p"}, "secret": SECRET_STEP}}],
        actions=_Leaky(),
    )
    assert "hunter2" not in str(report)
    assert report["steps"][0].get("url") is None


def test_a_flow_reads_a_kept_file_from_the_library_the_run_belongs_to():
    """`/flows/run` resolves the library to find the flow, and then the step
    that reads a kept file has to be answered by the same one. Over HTTP the
    ambient caller key is nobody, so without this the file was looked for in
    the shared `global` library (Copilot, #31)."""
    seen = {}

    class _Uploading:
        def upload_file(self, session_id, **kwargs):
            seen.update(kwargs)
            return {"url": "https://app.test/", "title": "t"}

        def page(self, session_id):
            return {"url": "https://app.test/", "title": "t"}

    report = run(
        _Uploading(),
        flow(
            [
                {
                    "tool": "upload_file",
                    "args": {"selector": {"css": "input"}, "file": "export.csv"},
                }
            ]
        ),
        "b",
        library="desktop",
    )
    assert report["status"] == "ok"
    assert seen["workspace"] == "desktop"


def test_a_step_can_never_name_another_callers_library():
    """The run OVERWRITES rather than filling a gap. `workspace` is not part of
    the saved-flow schema — `step_schemas` comes from the MCP tool, which omits
    it — so a document carrying one was hand-edited on disk and never validated.
    A step that could name a library would read another workspace's kept files
    (Copilot, #32)."""
    seen = {}

    class _Uploading:
        def upload_file(self, session_id, **kwargs):
            seen.update(kwargs)
            return {"url": "https://app.test/", "title": "t"}

        def page(self, session_id):
            return {"url": "https://app.test/", "title": "t"}

    run(
        _Uploading(),
        flow(
            [
                {
                    "tool": "upload_file",
                    "args": {
                        "selector": {"css": "input"},
                        "file": "x.csv",
                        "workspace": "somebody-else",
                    },
                }
            ]
        ),
        "b",
        library="desktop",
    )
    assert seen["workspace"] == "desktop"


def test_a_saved_flow_cannot_carry_a_library_selector():
    """The other half of the rule above, at the gate rather than at run time."""
    from kubed.selenium_flow.flows import document as flowdoc

    schemas = {
        "upload_file": {
            "type": "object",
            "properties": {"css": {"type": "string"}, "file": {"type": "string"}},
            "required": [],
        }
    }
    with pytest.raises(flowdoc.InvalidFlow) as refused:
        flowdoc.validate(
            {
                "steps": [
                    {
                        "tool": "upload_file",
                        "args": {
                            "selector": {"css": "input"},
                            "file": "x.csv",
                            "workspace": "other",
                        },
                    }
                ]
            },
            schemas,
        )
    assert "workspace" in " ".join(refused.value.problems)


def test_a_step_that_makes_a_file_says_where_it_went():
    """A screenshot's link has to reach the report without `return: true`.

    A flow takes one so somebody can see what it saw; a report that mentions no
    file cannot do that, and the pilot flying this found out only by querying
    the app's own API. The whole result still needs `return: true` — this is the
    file object alone (pilot report).
    """

    class Shoots(FakeActions):
        def screenshot(self, session_id, **kwargs):
            return {
                "url": "https://x.test/shot",
                "file": {
                    "name": "shot.png",
                    "url": "https://x.test/files/abc/shot.png?sig=1",
                },
            }

    report = run(Shoots(), flow([{"tool": "screenshot", "args": {}}]), "b")
    entry = report["steps"][0]
    assert entry["file"]["name"] == "shot.png"
    assert entry["file"]["url"].endswith("sig=1")
    assert "result" not in entry, "the full result still belongs to return: true"


def test_a_file_named_after_a_secret_is_not_reported():
    """Same terms the step's URL is withheld on: a value that must not be seen
    does not become visible by being a filename."""

    class ShootsASecret(FakeActions):
        def screenshot(self, session_id, **kwargs):
            return {"url": "https://x.test/", "file": {"name": "hunter2.png"}}

    steps = [
        {"tool": "write", "args": {"selector": {"css": "#q"}, "secret": SECRET_STEP}},
        {"tool": "screenshot", "args": {}},
    ]
    report = guarded(steps, actions=ShootsASecret())
    assert "hunter2" not in str(report)


# ---- a document somebody wrote by hand (R9) ----------------------------------
#
# A flow read from disk never passed through saving. Saving refuses all of these
# (test_flowdoc.py); the runner must not answer the same document with a crash.


@pytest.mark.parametrize(
    ("steps", "complaint"),
    [
        (["oops"], "must be an object with a tool and its params"),
        ("navigate", "steps must be a non-empty list"),
        ({"a": "b"}, "steps must be a non-empty list"),
    ],
    ids=["a step that is a string", "steps as a string", "steps as a mapping"],
)
def test_a_document_the_validator_would_refuse_is_a_failed_run(steps, complaint):
    report = run(FakeActions(), {"name": "login", "steps": steps}, "b")
    assert report["status"] == "failed"
    assert complaint in str(report)


# ---- the secret is lifted out before anything is substituted (X1) -----------


class Watching(FakeActions):
    """Records where the browser was asked about, in order with the steps."""

    def __init__(self):
        super().__init__()
        self.order = []

    def page(self, session_id):
        self.order.append("page")
        return {"url": "https://example.test/login", "title": "t"}

    def _record(self, tool, session_id, **kwargs):
        self.order.append(tool)
        return super()._record(tool, session_id, **kwargs)


class Asked(Vault):
    """A catalogue that remembers which name it was asked for."""

    def __init__(self):
        super().__init__()
        self.names = []

    def entry(self, name):
        self.names.append(name)
        return super().entry(name)


def test_a_parameter_can_never_reach_the_name_of_a_secret():
    """The secret is popped before substitution, so a caller's parameter cannot
    choose which secret is typed (X1)."""
    vault = Asked()
    document = {
        "name": "login",
        "parameters": {"properties": {"who": {"type": "string"}}},
        "steps": [
            {
                "tool": "write",
                "args": {
                    "selector": {"css": "#p"},
                    "secret": {"name": "${who}", "key": "password"},
                },
            }
        ],
    }
    run(Watching(), document, "b", params={"who": "root-password"}, catalogue=vault)
    assert set(vault.names) == {"${who}"}, "the reference was substituted"


def test_the_page_is_read_only_for_a_step_that_binds_a_secret():
    """Reading it costs a WebDriver round trip, and only a secret has a leash to
    check against it (X1)."""
    plain = Watching()
    run(plain, flow(SIMPLE), "b")
    assert "page" not in plain.order

    bound = Watching()
    steps = [
        {"tool": "navigate", "args": {"url": "https://example.test/login"}},
        {"tool": "write", "args": {"selector": {"css": "#p"}, "secret": SECRET_STEP}},
    ]
    report = run(bound, flow(steps), "b", catalogue=Vault())
    assert report["status"] == "ok"
    assert bound.order == ["navigate", "page", "write"], (
        "read once, before the keystroke"
    )


def test_a_failed_step_says_one_line_not_the_driver_s_stack_trace():
    """Found live: a step's error was the exception's whole text - Selenium's
    `Message:` prefix and twenty `#0 0x5c3c... <unknown>` frames - where a
    single call answers one line (`faults.message`)."""
    from selenium.common.exceptions import WebDriverException

    class Renderer(FakeActions):
        def navigate(self, session_id, **kwargs):
            raise WebDriverException(
                "timeout: Timed out receiving message from renderer: 10.000\n"
                "  (Session info: chrome=152.0.7977.82)",
                stacktrace=[
                    "#0 0x5c3ce3ab803a <unknown>",
                    "#1 0x5c3ce34204c9 <unknown>",
                ],
            )

    report = run(Renderer(), flow([{"tool": "navigate", "args": {"url": "x"}}]), "b")
    error = report["steps"][0]["error"]
    assert error.startswith("timeout: Timed out receiving message from renderer")
    assert "Stacktrace" not in error
    assert "0x5c3c" not in error
    assert not error.startswith("Message:")
    # One line: Chrome's "(Session info: …)" line goes too (Copilot, #53).
    assert "\n" not in error
    assert "Session info" not in error


# ---- what capture hears: the value bound, and every step that acted -------------


class Seen(FakeActions):
    """FakeActions that note each action among the hooks' calls."""

    def __init__(self, order, **kwargs):
        super().__init__(**kwargs)
        self.order = order

    def _record(self, tool, session_id, **kwargs):
        self.order.append(("acted", tool))
        return super()._record(tool, session_id, **kwargs)


def test_a_bound_value_is_handed_over_before_the_step_acts():
    order = []
    steps = [
        {"tool": "navigate", "args": {"url": "x"}},
        {
            "tool": "write",
            "args": {"selector": {"css": "#password"}, "secret": SECRET_STEP},
        },
    ]
    run(
        Seen(order),
        flow(steps),
        "b",
        catalogue=Vault("a b"),
        bound=lambda forms: order.append(("bound", frozenset(forms))),
    )
    assert order == [
        ("acted", "navigate"),
        ("bound", frozenset(redaction.Forms.of("a b", ID))),
        ("acted", "write"),
    ]


def test_every_step_that_acted_is_done_once_with_its_failure():
    done = []
    steps = [
        {"tool": "navigate", "args": {"url": "x"}, "onError": "continue"},
        {"tool": "interact", "args": {"action": "click", "selector": {"css": "b"}}},
        {"tool": "navigate", "args": {"url": "y"}},
    ]
    run(
        FakeActions(fail_on={1, 2}),
        flow(steps),
        "b",
        step_done=lambda tool, error: done.append((tool, type(error).__name__)),
    )
    assert done == [("navigate", "RuntimeError"), ("interact", "RuntimeError")]
    done.clear()
    run(
        FakeActions(),
        flow(SIMPLE),
        "b",
        step_done=lambda tool, error: done.append((tool, error)),
    )
    assert done == [("navigate", None), ("write", None), ("interact", None)]


def test_a_step_refused_before_acting_is_never_done():
    done = []
    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#password"}, "secret": SECRET_STEP},
        },
    ]
    report = run(
        FakeActions(),
        flow(steps),
        "b",
        step_done=lambda tool, error: done.append(tool),
    )
    assert report["status"] == "failed" and done == []


# ---- the secrets in scope: armed by scope, not by use (spec 2026-11-14-secret-scope) --

IN_SCOPE = "alpha-11"
IN_SCOPE_ID = ("a", "password")
IN_SCOPE_M = "[secret:a/password]"


class Echoing(FakeActions):
    """A page that shows a value nobody typed in this run, on a step that says
    so, and lands on a URL carrying it when it navigates."""

    def extract(self, session_id, **kwargs):
        return {
            **self._record("extract", session_id, **kwargs),
            "text": f"signed in with {IN_SCOPE}",
        }

    def navigate(self, session_id, **kwargs):
        self._record("navigate", session_id, **kwargs)
        return {"url": f"https://a.test/?q={IN_SCOPE}", "title": "t"}

    def page(self, session_id):
        return {"url": f"https://a.test/failed?q={IN_SCOPE}", "title": IN_SCOPE}


def scope(asked=None):
    """An `in_scope` hook: the value is in scope after every step, and each
    call is noted in ``asked``."""

    def in_scope(result):
        if asked is not None:
            asked.append(result)
        return redaction.Forms.of(IN_SCOPE, IN_SCOPE_ID)

    return in_scope


def test_a_step_echoing_a_value_never_typed_in_this_run_is_marked():  # ruling 1
    """`Run.seen` was per run: only a value this run typed was hidden. A value
    allowed on the page is hidden whoever typed it, or nobody."""
    asked = []
    steps = [{"tool": "extract", "args": {}, "return": True}]
    report = run(Echoing(), flow(steps), "b", in_scope=scope(asked))
    assert report["steps"][0]["result"]["text"] == f"signed in with {IN_SCOPE_M}"
    assert IN_SCOPE not in json.dumps(report)
    # Asked with the step's own result, raw: its URL is where the step ran.
    assert asked == [
        {
            "url": "https://example.test/extract",
            "title": "Extract",
            "text": f"signed in with {IN_SCOPE}",
        }
    ]


def test_a_failed_step_is_scrubbed_with_every_leashed_secret():  # in_scope(None)
    asked = []
    actions = Echoing(fail_on={"interact"}, error=f"no button on ?q={IN_SCOPE}")
    steps = [
        {"tool": "interact", "args": {"action": "click", "selector": {"css": "b"}}}
    ]
    report = run(actions, flow(steps), "b", in_scope=scope(asked))
    assert asked == [None]  # a failed step has no result: its origin is unknown
    assert report["status"] == "failed"
    assert IN_SCOPE_M in report["steps"][0]["error"]
    assert IN_SCOPE not in json.dumps(report)
    assert report["url_redacted"] is True  # the page it failed on carries it


def test_the_run_url_is_withheld_when_it_carries_an_in_scope_value():  # ruling 21
    steps = [{"tool": "navigate", "args": {"url": "https://a.test/"}}]
    report = run(Echoing(), flow(steps), "b", in_scope=scope())
    assert report["url_redacted"] is True
    assert "url" not in report["steps"][0]  # never reported as a place it went
    assert report["url"] == f"https://a.test/?q={IN_SCOPE_M}"


def test_a_step_whose_scrub_fails_stops_the_run_whatever_it_says(caplog):  # ruling 2
    def broken(result):
        raise RuntimeError(f"cannot read {IN_SCOPE}")

    steps = [
        {"tool": "extract", "args": {}, "return": True, "onError": "continue"},
        {"tool": "navigate", "args": {"url": "https://a.test/"}},
    ]
    actions = Echoing()
    report = run(actions, flow(steps), "b", in_scope=broken)
    assert report["status"] == "failed" and report["steps_run"] == 1
    assert report["steps"][0]["ok"] is False
    assert report["steps"][0]["error"] == faults.SCRUB_FAILED
    assert "result" not in report["steps"][0]
    assert [c[0] for c in actions.calls] == ["extract"]
    assert IN_SCOPE not in json.dumps(report) + caplog.text


def test_a_failed_step_whose_scrub_fails_says_only_the_sentence():
    def broken(result):
        raise RuntimeError("no")

    actions = Echoing(fail_on={"extract"}, error=f"no {IN_SCOPE} here")
    report = run(actions, flow([{"tool": "extract", "args": {}}]), "b", in_scope=broken)
    assert report["steps"][0]["error"] == faults.SCRUB_FAILED
    assert IN_SCOPE not in json.dumps(report)


def test_without_a_hook_a_run_reads_nothing_new():  # Review Focus 1
    """No hook (a run with secrets off) is an empty set: the report is the
    one a run gave before scope, value and all."""
    report = run(
        Echoing(), flow([{"tool": "extract", "args": {}, "return": True}]), "b"
    )
    assert report["steps"][0]["result"]["text"] == f"signed in with {IN_SCOPE}"


def test_a_run_scrubs_each_step_with_the_origins_it_began_and_ended_on(monkeypatch):
    """`run_for`'s hook: before is where the step began, after is where its
    result says it is; a failed step's after is unknown."""
    from kubed.selenium_flow.flows import api as flowapi
    from kubed.selenium_flow.workspace.store import MemoryStore
    from kubed.selenium_flow.workspace.workspaces import Caller, Workspaces

    from .conftest import RecordingActions
    from .fakes import FakeCatalogue

    a, b = "https://a.test", "https://b.test"
    catalogue = FakeCatalogue({a: {IN_SCOPE_ID: IN_SCOPE}, b: {}})
    workspaces = Workspaces(RecordingActions(), MemoryStore(), catalogue=catalogue)
    workspaces.open_browser(Caller("w"), url=f"{b}/")
    seen = {}

    def step(kw, tool, result):
        kw["before_step"]({"tool": tool}, 3)
        forms = kw["in_scope"](result)
        kw["step_done"](tool, None if result is not None else RuntimeError("x"))
        return forms

    def run_one(*_args, **kw):
        seen["stayed"] = step(kw, "extract", {"url": f"{b}/x", "title": "t"})
        seen["moved"] = step(kw, "navigate", {"url": f"{a}/", "title": "t"})
        seen["leashed_before_failing"] = catalogue.calls["leashed"]
        seen["failed"] = step(kw, "interact", None)
        return {"status": "failed", "steps": []}

    monkeypatch.setattr(flowapi, "run_one", run_one)
    try:
        flowapi.run_for(
            SimpleNamespace(get=lambda workspace, name: {"steps": []}),
            workspaces.actions,
            workspaces,
            "w",
            "login",
        )
        assert not seen["stayed"]  # nothing allowed on b: nothing to scan
        assert seen["moved"].ids == {IN_SCOPE_ID}  # a's, read when it arrived
        assert seen["leashed_before_failing"] == 0
        assert seen["failed"].ids == {IN_SCOPE_ID}  # unknown: every leashed secret
        assert catalogue.calls["leashed"] == 1
        assert (
            workspaces.origins.current(
                "w/default", record_of(workspaces.store, "w").session_id
            )
            == a
        )
    finally:
        workspaces.scrubber.close()


def test_a_steps_summary_is_scrubbed_with_its_scope():
    """An argument holding a value allowed where the step ran: its summary says
    the marker, beside the URL the report withholds."""
    steps = [{"tool": "navigate", "args": {"url": f"https://a.test/?q={IN_SCOPE}"}}]
    report = run(Echoing(), flow(steps), "b", in_scope=scope())
    assert IN_SCOPE_M in report["steps"][0]["summary"]
    assert IN_SCOPE not in json.dumps(report)


def test_a_failed_steps_summary_is_scrubbed_too():
    steps = [{"tool": "navigate", "args": {"url": f"https://a.test/?q={IN_SCOPE}"}}]
    report = run(Echoing(fail_on={"navigate"}), flow(steps), "b", in_scope=scope())
    assert report["status"] == "failed" and IN_SCOPE not in json.dumps(report)


def test_a_step_that_could_not_be_checked_says_no_summary():
    def broken(result):
        raise RuntimeError("no")

    steps = [{"tool": "navigate", "args": {"url": f"https://a.test/?q={IN_SCOPE}"}}]
    report = run(Echoing(), flow(steps), "b", in_scope=broken)
    assert "summary" not in report["steps"][0]
    assert IN_SCOPE not in json.dumps(report)


def test_the_progress_line_hides_what_the_run_typed():
    """`before_step` is told before the step's scope is known: what the run has
    typed is hidden from it already."""
    entries = []
    steps = [
        {"tool": "write", "args": {"selector": {"css": "#q"}, "secret": SECRET_STEP}},
        {"tool": "navigate", "args": {"url": "https://x.test/?q=hunter2"}},
    ]
    run(
        FakeActions(),
        flow(steps),
        "b",
        catalogue=Vault(),
        before_step=lambda entry, total: entries.append(entry),
    )
    assert "hunter2" not in json.dumps(entries)
    assert M in entries[1]["summary"]


def _progress_run(monkeypatch, broken=False):
    """`run_for` on a browser at a.test, a step whose argument holds the value,
    and the progress lines its caller is handed."""
    from kubed.selenium_flow.flows import api as flowapi
    from kubed.selenium_flow.workspace.store import MemoryStore
    from kubed.selenium_flow.workspace.workspaces import Caller, Workspaces

    from .conftest import RecordingActions
    from .fakes import FakeCatalogue

    catalogue = FakeCatalogue({"https://a.test": {IN_SCOPE_ID: IN_SCOPE}})
    workspaces = Workspaces(RecordingActions(), MemoryStore(), catalogue=catalogue)
    workspaces.open_browser(Caller("w"), url="https://a.test/")
    if broken:
        catalogue.fail_forms_for = catalogue.fail_leashed = True
        catalogue.rotate(catalogue.scopes)  # the next scrub reads again, and fails
    lines = []

    def run_one(*_args, **kw):
        kw["before_step"](
            {"n": 1, "tool": "navigate", "summary": f"navigate url='?q={IN_SCOPE}'"}, 1
        )
        return {"status": "ok", "steps": []}

    monkeypatch.setattr(flowapi, "run_one", run_one)
    try:
        flowapi.run_for(
            SimpleNamespace(get=lambda workspace, name: {"steps": []}),
            workspaces.actions,
            workspaces,
            "w",
            "login",
            before_step=lambda entry, total: lines.append(entry),
        )
    finally:
        workspaces.scrubber.close()
    return lines


def test_the_progress_line_is_scrubbed_with_where_the_step_begins(monkeypatch):
    lines = _progress_run(monkeypatch)
    assert lines[0]["summary"] == f"navigate url='?q={IN_SCOPE_M}'"


def test_a_progress_line_that_cannot_be_checked_says_only_the_tool(monkeypatch):
    lines = _progress_run(monkeypatch, broken=True)
    assert lines[0]["summary"] == "navigate"


# ---- following tabs (FLOW-59) -------------------------------------------------


def test_each_step_checks_the_tabs_before_and_after_it_acts():
    order = []

    class Ordered(FakeActions):
        def _record(self, tool, session_id, **kwargs):
            order.append(tool)
            return super()._record(tool, session_id, **kwargs)

    def tabs(after, failure):
        order.append("tabs:after" if after else "tabs:before")
        return {}

    steps = [
        {"tool": "navigate", "args": {"url": "https://example.test/"}},
        {"tool": "extract", "args": {"selector": {"css": "h1"}}},
    ]
    run(Ordered(), flow(steps), "b", tabs=tabs)
    assert order == [
        "tabs:before",
        "navigate",
        "tabs:after",
        "tabs:before",
        "extract",
        "tabs:after",
    ]


def test_the_before_check_runs_before_a_secret_is_checked_against_the_page():
    order = []

    class Reading(FakeActions):
        def page(self, session_id):
            order.append("page")
            return {"url": "https://example.test/", "title": "t"}

    def tabs(after, failure):
        order.append("tabs:after" if after else "tabs:before")
        return {}

    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#p"}, "secret": SECRET_STEP},
        }
    ]
    run(Reading(), flow(steps), "b", catalogue=Vault(), tabs=tabs)
    assert order[0] == "tabs:before"
    assert order.index("tabs:before") < order.index("page")


def test_a_step_whose_tab_closed_fails_and_its_on_error_applies():
    def tabs(after, failure):
        if after and failure is not None:
            raise faults.TabClosed("t1", "https://example.test/")
        return {}

    steps = [
        {
            "tool": "write",
            "args": {"selector": {"css": "#a"}, "text": "x"},
            "onError": "continue",
        },
        {"tool": "navigate", "args": {"url": "https://example.test/"}},
    ]
    actions = FakeActions(fail_on={"write"})
    report = run(actions, flow(steps), "b", tabs=tabs)
    assert [tool for tool, _, _ in actions.calls] == ["write", "navigate"]
    assert report["steps"][0]["ok"] is False
    assert "now on t1" in report["steps"][0]["error"]
    assert report["steps"][1]["ok"] is True


def test_a_failing_before_check_fails_the_step_without_acting():
    def tabs(after, failure):
        if not after:
            raise RuntimeError("grid gone")
        return {}

    actions = FakeActions()
    report = run(actions, flow(SIMPLE[:1]), "b", tabs=tabs)
    assert actions.calls == []
    assert report["status"] == "failed"
    assert "grid gone" in report["steps"][0]["error"]


def test_a_steps_result_carries_what_the_tabs_did():
    popup = {"tab": "t2", "url": "https://p.example.test/", "title": "P"}
    opened = [{"tab": "t2", "url": "https://p.example.test/"}]

    def tabs(after, failure):
        return {"opened": opened, **popup} if after else {}

    report = run(FakeActions(), flow(SIMPLE[:1]), "b", verbose=True, tabs=tabs)
    result = report["steps"][0]["result"]
    assert result["tab"] == "t2" and result["opened"] == opened
    assert result["in_frame"] is False
