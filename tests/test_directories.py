"""The skill's folders as SEP-2640 directory resources, and the index files beside them.

A folder is read two ways: ``resources/directory/read``, which a proxy that
does not know the method refuses, and ``_index.json`` / ``_index.md``, which
plain ``resources/read`` reaches anywhere. Every test goes through a real
client, and the two ways are checked against each other rather than against
the provider's own helpers.
"""

import json

import pytest
from fastmcp import Client
from mcp.shared.exceptions import MCPError
from mcp_types import INVALID_PARAMS

from kubed.selenium_flow.mcp import skill as skill_module

from .fakes import request

pytestmark = pytest.mark.unit

# The entry point's folders; every skill is laid out the same way.
SKILL = "driving-a-browser"
ROOT = f"skill://selenium-flow/{SKILL}"
REFERENCES = f"{ROOT}/references"
SKILL_DIR = skill_module.skills_path() / SKILL
DIRECTORY = "inode/directory"


def reference_uris() -> list[str]:
    """The reference files on disk, as the URIs they are served at."""
    return sorted(
        f"{REFERENCES}/{p.name}"
        for p in (SKILL_DIR / "references").iterdir()
        if p.is_file()
    )


async def read_json(client, uri: str):
    contents = await client.read_resource(uri)
    assert contents[0].mime_type == "application/json"
    return json.loads(contents[0].text)


# ---- the index files ---------------------------------------------------------


async def test_index_json_reads_beside_each_folder(server):
    async with Client(server.mcp.server) as client:
        root = await read_json(client, f"{ROOT}/_index.json")
        references = await read_json(client, f"{REFERENCES}/_index.json")
    assert [r["uri"] for r in root] == [f"{ROOT}/SKILL.md", REFERENCES]
    assert [r["uri"] for r in references] == reference_uris()


@pytest.mark.parametrize("folder", [ROOT, REFERENCES])
async def test_index_md_is_one_line_per_child(server, folder):
    async with Client(server.mcp.server) as client:
        children = await read_json(client, f"{folder}/_index.json")
        contents = await client.read_resource(f"{folder}/_index.md")
    assert contents[0].mime_type == "text/markdown"
    assert contents[0].text.splitlines() == [
        f"{c['uri']}: {c['description']}" for c in children
    ]


async def test_a_folder_child_is_a_directory_resource(server):
    async with Client(server.mcp.server) as client:
        root = await read_json(client, f"{ROOT}/_index.json")
    folder = next(r for r in root if r["uri"] == REFERENCES)
    assert folder["mimeType"] == DIRECTORY
    assert folder["name"] == f"selenium-flow/{SKILL}/references"
    assert SKILL in folder["description"]


async def test_no_folder_uri_ends_in_a_slash(server):
    async with Client(server.mcp.server) as client:
        root = await read_json(client, f"{ROOT}/_index.json")
    folders = [r["uri"] for r in root if r["mimeType"] == DIRECTORY]
    assert folders
    assert not [uri for uri in folders if uri.endswith("/")]


async def test_a_markdown_child_is_described_by_its_heading(server):
    async with Client(server.mcp.server) as client:
        references = await read_json(client, f"{REFERENCES}/_index.json")
    interaction = next(r for r in references if r["uri"].endswith("/INTERACTION.md"))
    assert interaction["description"] == "Acting on a page"
    assert interaction["mimeType"] == "text/markdown"


async def test_skill_md_is_described_as_the_listing_describes_it(server):
    async with Client(server.mcp.server) as client:
        listed = next(
            r for r in await client.list_resources() if str(r.uri) == f"{ROOT}/SKILL.md"
        )
        root = await read_json(client, f"{ROOT}/_index.json")
    assert root[0]["description"] == listed.description


async def test_folders_and_indexes_are_unlisted(server):
    async with Client(server.mcp.server) as client:
        rows = await client.list_resources()
        templates = await client.list_resource_templates()
    uris = [str(r.uri) for r in rows]
    # A skill's folders; a resource library's folders are listed (RES-9).
    assert not [
        r
        for r in rows
        if r.mime_type == DIRECTORY and str(r.uri).startswith("skill://")
    ]
    assert not [u for u in uris if "/_index." in u or u in (ROOT, REFERENCES)]
    assert not [t for t in templates if t.uri_template.startswith("skill://")]


async def test_the_manifest_is_never_a_child_and_still_reads(server):
    async with Client(server.mcp.server) as client:
        root = await read_json(client, f"{ROOT}/_index.json")
        manifest = await read_json(client, f"{ROOT}/_manifest")
    assert not [r for r in root if "_manifest" in r["uri"] or "_index" in r["uri"]]
    assert "references/INTERACTION.md" in [f["path"] for f in manifest["files"]]


async def test_an_index_of_no_folder_is_not_found(server):
    async with Client(server.mcp.server) as client:
        with pytest.raises(MCPError) as caught:
            await client.read_resource(f"{ROOT}/nope/_index.json")
    assert caught.value.error.code == INVALID_PARAMS
    assert caught.value.error.message.startswith("Resource not found")


# ---- resources/directory/read --------------------------------------------------

METHOD = "resources/directory/read"


async def read_directory(client, **params) -> dict:
    return await request(client, METHOD, **params)


async def test_the_root_lists_its_direct_children(server):
    async with Client(server.mcp.server) as client:
        result = await read_directory(client, uri=ROOT)
    assert [r["uri"] for r in result["resources"]] == [f"{ROOT}/SKILL.md", REFERENCES]
    assert result["resources"][1]["mimeType"] == DIRECTORY
    assert "nextCursor" not in result


async def test_descending_lists_the_folder_alone(server):
    async with Client(server.mcp.server) as client:
        result = await read_directory(client, uri=REFERENCES)
    assert [r["uri"] for r in result["resources"]] == reference_uris()


@pytest.mark.parametrize("folder", [ROOT, REFERENCES])
async def test_the_method_returns_what_the_index_holds(server, folder):
    async with Client(server.mcp.server) as client:
        result = await read_directory(client, uri=folder)
        index = await read_json(client, f"{folder}/_index.json")
    assert result["resources"] == index


async def test_a_file_child_is_its_resources_list_row(server):
    async with Client(server.mcp.server) as client:
        listed = next(
            r
            for r in (await client.session.list_resources()).resources
            if str(r.uri) == f"{ROOT}/SKILL.md"
        )
        result = await read_directory(client, uri=ROOT)
    row = listed.model_dump(mode="json", by_alias=True, exclude_none=True)
    assert result["resources"][0] == row


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"uri": f"{ROOT}/nope"}, "Directory not found"),
        ({"uri": f"{ROOT}/SKILL.md"}, "Directory not found"),
        ({"uri": f"{REFERENCES}/"}, "Directory not found"),
        ({"uri": f"{ROOT}/"}, "Directory not found"),
        ({"uri": "workspace://current"}, "Directory not found"),
        ({"uri": ROOT, "cursor": "abc"}, "Invalid directory cursor"),
        ({"uri": ROOT, "cursor": "0"}, "Invalid directory cursor"),
        ({"uri": ROOT, "cursor": "99"}, "Invalid directory cursor"),
        ({"uri": ROOT, "cursor": "1" * 5000}, "Invalid directory cursor"),
        ({"uri": ""}, ""),
        ({}, ""),
    ],
    ids=[
        "missing",
        "file",
        "trailing-slash",
        "root-slash",
        "other-scheme",
        "cursor-text",
        "cursor-zero",
        "cursor-past-end",
        "cursor-5000-digits",
        "empty-uri",
        "no-uri",
    ],
)
async def test_refusals_are_invalid_params(server, params, message):
    async with Client(server.mcp.server) as client:
        with pytest.raises(MCPError) as caught:
            await read_directory(client, **params)
    assert caught.value.error.code == INVALID_PARAMS
    assert message in str(caught.value)


# ---- a folder reads as its index (SURF-51) -------------------------------------

PROMPTS = "prompt://selenium-flow"
AGENTS = "agent://selenium-flow"


async def index_of(client, folder: str) -> str:
    (index,) = await client.read_resource(f"{folder}/_index.md")
    return index.text


@pytest.mark.parametrize("folder", [ROOT, REFERENCES, PROMPTS, AGENTS])
async def test_reading_a_folder_returns_its_index(server, folder):
    async with Client(server.mcp.server) as client:
        (read,) = await client.read_resource(folder)
        index = await index_of(client, folder)
    assert read.mime_type == "text/markdown"
    assert read.text == index


async def test_a_trailing_slash_is_a_plain_miss(server):
    async with Client(server.mcp.server) as client:
        with pytest.raises(MCPError) as caught:
            await client.read_resource(f"{REFERENCES}/")
    assert caught.value.error.code == INVALID_PARAMS
    assert "_index" not in caught.value.error.message


@pytest.mark.parametrize("folder", [REFERENCES, PROMPTS, AGENTS])
async def test_read_resource_reads_a_folder_as_its_index(server, folder):
    async with Client(server.mcp.server) as client:
        result = await client.call_tool(
            "read_resource", {"uri": folder}, raise_on_error=False
        )
        index = await index_of(client, folder)
    assert not result.is_error
    assert result.content[0].text == index


async def test_show_draws_a_skill_folder_as_its_index(server):
    async with Client(server.mcp.server) as client:
        result = await client.call_tool("show", {"uri": REFERENCES})
        index = await index_of(client, REFERENCES)
    assert result.structured_content["data"] == index


@pytest.mark.parametrize("folder", [ROOT, PROMPTS, AGENTS])
async def test_show_refuses_a_folder_no_view_matches(server, folder):
    from fastmcp.exceptions import ToolError

    async with Client(server.mcp.server) as client:
        with pytest.raises(ToolError, match="has no view"):
            await client.call_tool("show", {"uri": folder})


async def test_the_method_resolves_dot_segments_as_a_read_does(server):
    dotted = f"{ROOT}/x/../references"
    async with Client(server.mcp.server) as client:
        listed = await read_directory(client, uri=dotted)
        index = await read_json(client, f"{dotted}/_index.json")
    assert [r["uri"] for r in listed["resources"]] == reference_uris()
    assert [r["uri"] for r in index] == reference_uris()
