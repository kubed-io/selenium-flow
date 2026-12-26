"""Temp secrets: an admin adds, deletes and moves the ones kept in the store.

Never a value in an answer, a log line or an error, and a request body is never
logged: a refusal names the action, the scope and the name only.
"""

from __future__ import annotations

import logging

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse

from ... import faults
from ...secrets import TEMP_GLOBAL_HOLDER, TEMP_OWN_HOLDER
from ...temp_secrets import GLOBAL, parse
from .. import answer
from .workspaces import library

log = logging.getLogger(__name__)

HELD = "{holder} is named `{name}`: add this one under another name"
MAPPED = "{holder} is named `{name}`: change it where it is defined"
MOVE_HELD = "{holder} is named `{name}`: it cannot move to global under that name"
OWN_HOLDERS = {True: TEMP_GLOBAL_HOLDER, False: TEMP_OWN_HOLDER}
NOT_FOUND = "there is no temp secret named `{name}` here"
NOT_A_WORKSPACE = (
    "`global` is not a workspace: add a global temp secret with POST /admin/secrets"
)
BAD_TARGET = "`to` is `global`: a temp secret moves only to the global scope"
CANNOT_MOVE = (
    "its value cannot be decrypted with this server's key, so it cannot move: "
    "delete it and add it again"
)


def mount(mcp, catalogue, temp, prefix, guarded, changes) -> None:
    """Mount the five routes that change the temp secrets."""

    def workspace_of(key: str) -> str:
        workspace = library(key)
        if workspace == GLOBAL:
            raise ValueError(NOT_A_WORKSPACE)
        return workspace

    async def add(request: Request, scope: str, workspace: str | None) -> JSONResponse:
        new = parse(await answer.read_body(request))

        def land() -> dict:
            holder = catalogue.holder_of(new.name, workspace)
            # The same scope's own temp holder is the `NX`'s to decide.
            own = OWN_HOLDERS[workspace is None]
            if holder is not None and holder != own:
                raise faults.Conflict(HELD.format(holder=holder, name=new.name))
            if not temp.add(scope, new):
                raise faults.Conflict(HELD.format(holder=own, name=new.name))
            return temp.entry(scope, new.name)

        entry = await run_in_threadpool(land)
        where = {"workspace": workspace} if workspace else {}
        return JSONResponse(
            {
                "added": True,
                "scope": "workspace" if workspace else "global",
                **where,
                "entry": entry,
            },
            status_code=201,
        )

    async def delete(scope: str, workspace: str | None, name: str) -> JSONResponse:
        def gone() -> None:
            if temp.delete(scope, name):
                return
            holder = catalogue.holder_of(name, workspace)
            if holder is not None and holder not in OWN_HOLDERS.values():
                raise faults.Conflict(MAPPED.format(holder=holder, name=name))
            raise faults.NotFound(NOT_FOUND.format(name=name))

        await run_in_threadpool(gone)
        where = {"workspace": workspace} if workspace else {}
        return JSONResponse(
            {
                "deleted": True,
                "scope": "workspace" if workspace else "global",
                **where,
                "name": name,
            }
        )

    @mcp.custom_route(
        f"{prefix}/admin/secrets", methods=["POST"], name="admin_add_secret"
    )
    @guarded
    @changes
    async def admin_add_secret(request: Request) -> JSONResponse:
        """Add a global temp secret: 201 with its entry, never a value."""
        try:
            return await add(request, GLOBAL, None)
        except Exception as exc:  # noqa: BLE001 - errors.py says what it means
            return answer.refused(exc, "adding a global temp secret", log)

    @mcp.custom_route(
        f"{prefix}/admin/secrets/{{name}}",
        methods=["DELETE"],
        name="admin_delete_secret",
    )
    @guarded
    @changes
    async def admin_delete_secret(request: Request) -> JSONResponse:
        """Delete a global temp secret, a shadowed one included."""
        name = request.path_params["name"]
        try:
            return await delete(GLOBAL, None, name)
        except Exception as exc:  # noqa: BLE001 - errors.py says what it means
            return answer.refused(exc, f"deleting global temp secret {name}", log)

    @mcp.custom_route(
        f"{prefix}/admin/workspaces/{{key}}/secrets",
        methods=["POST"],
        name="admin_add_workspace_secret",
    )
    @guarded
    @changes
    async def admin_add_workspace_secret(request: Request) -> JSONResponse:
        """Add a temp secret to one workspace: 201 with its entry."""
        key = request.path_params["key"]
        try:
            workspace = workspace_of(key)
            return await add(request, workspace, workspace)
        except Exception as exc:  # noqa: BLE001 - errors.py says what it means
            return answer.refused(exc, f"adding a temp secret in {key}", log)

    @mcp.custom_route(
        f"{prefix}/admin/workspaces/{{key}}/secrets/{{name}}",
        methods=["DELETE"],
        name="admin_delete_workspace_secret",
    )
    @guarded
    @changes
    async def admin_delete_workspace_secret(request: Request) -> JSONResponse:
        """Delete one workspace's temp secret, a shadowed one included."""
        key = request.path_params["key"]
        name = request.path_params["name"]
        try:
            workspace = workspace_of(key)
            return await delete(workspace, workspace, name)
        except Exception as exc:  # noqa: BLE001 - errors.py says what it means
            return answer.refused(exc, f"deleting temp secret {name} in {key}", log)

    @mcp.custom_route(
        f"{prefix}/admin/workspaces/{{key}}/secrets/{{name}}/move",
        methods=["POST"],
        name="admin_move_secret",
    )
    @guarded
    @changes
    async def admin_move_secret(request: Request) -> JSONResponse:
        """Move one workspace's temp secret to global, keeping its time left."""
        key = request.path_params["key"]
        name = request.path_params["name"]
        try:
            body = await answer.read_body(request)
            if not isinstance(body, dict) or body.get("to") != GLOBAL:
                raise ValueError(BAD_TARGET)
            workspace = workspace_of(key)

            def moved() -> None:
                holder = catalogue.holder_of(name)
                if holder is not None:
                    raise faults.Conflict(MOVE_HELD.format(holder=holder, name=name))
                result = temp.move(workspace, name, GLOBAL)
                match result:
                    case "moved":
                        return
                    case "absent":
                        raise faults.NotFound(NOT_FOUND.format(name=name))
                    case "taken":
                        raise faults.Conflict(
                            MOVE_HELD.format(holder="a global temp secret", name=name)
                        )
                    case "unsealed":
                        raise faults.Conflict(CANNOT_MOVE)
                    case _:
                        raise RuntimeError(f"unexpected move result {result!r}")

            await run_in_threadpool(moved)
            return JSONResponse(
                {"moved": True, "from": workspace, "workspace": GLOBAL, "name": name}
            )
        except Exception as exc:  # noqa: BLE001 - errors.py says what it means
            return answer.refused(exc, f"moving temp secret {name} from {key}", log)
