"""The README is also the Docker Hub description, which has a hard limit.

Docker Hub truncates a repository description at 25,000 bytes. The publish
workflow pushes README.md as that description, so exceeding the limit does not
fail anything — it silently ships a manual that stops mid-sentence, and says so
only in a build warning nobody reads.

This is here because it happened: the README passed 25,000 bytes while tools
were being added, and the truncation was noticed in a workflow log rather than
by anyone reading the page.
"""

import pathlib

import pytest

pytestmark = pytest.mark.unit

# Docker Hub's documented ceiling for a repository description.
DOCKER_HUB_LIMIT = 25_000
README = pathlib.Path(__file__).parent.parent / "README.md"


def test_the_readme_fits_docker_hubs_description_limit():
    size = len(README.read_bytes())
    assert size <= DOCKER_HUB_LIMIT, (
        f"README.md is {size} bytes, over Docker Hub's {DOCKER_HUB_LIMIT}-byte "
        f"limit by {size - DOCKER_HUB_LIMIT}. It would be published truncated. "
        "Move contributor material to CONTRIBUTING.md and design rationale to "
        "AGENTS.md — the README advertises, those two explain."
    )


def test_the_actions_the_readme_names_exist_and_are_counted_right():
    """The README names a few actions and a count; the full table is the wiki's Actions page."""
    import re

    from kubed.selenium_flow.core.capabilities import CAPABILITIES

    text = README.read_text()
    names = {c.name for c in CAPABILITIES}
    linked = set(
        re.findall(
            r"\[`(\w+)`\]\(https://github\.com/kubed-io/selenium-flow/wiki/(\w+)\)",
            text,
        )
    )
    assert linked, "the README links no action pages"
    flows = {"run_flow", "save_flow", "delete_flow", "keep_file"}
    for name, page in linked:
        assert name == page, f"[`{name}`] links the {page} page"
        assert name in names | flows, (
            f"the README links `{name}`, which is not an action"
        )
    assert "https://github.com/kubed-io/selenium-flow/wiki/Actions" in text
    words = {
        17: "Seventeen",
        18: "Eighteen",
        19: "Nineteen",
        20: "Twenty",
        21: "Twenty-one",
    }
    assert f"{words[len(CAPABILITIES)]} actions," in text
