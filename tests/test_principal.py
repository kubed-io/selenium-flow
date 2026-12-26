"""Who a verified caller is, in selenium-flow's words (AUTH-57)."""

import pytest
from kubed.mcp.auth import Principal

from kubed.selenium_flow.principal import (
    TOKEN,
    opener,
    ours,
    roles_in,
    status,
    subject_of,
)

pytestmark = pytest.mark.unit

ANONYMOUS = Principal("anonymous", "anonymous")


def test_the_anonymous_caller_is_no_principal():
    assert ours(ANONYMOUS) is None
    assert subject_of(None) == "default"
    assert status(None) is None
    assert opener(None) is None


def test_an_unmapped_anonymous_caller_has_no_subject():
    with pytest.raises(ValueError):
        subject_of(ANONYMOUS)


def test_the_token_is_admin_as_before():
    assert ours(TOKEN) is TOKEN
    assert subject_of(TOKEN) == "admin"
    assert status(TOKEN) == {"kind": "admin"}
    assert opener(TOKEN) == {"kind": "admin", "username": None}


def test_a_sub_of_default_is_oidc_default():
    p = ours(Principal("oidc", "default"))
    assert subject_of(p) == "oidc:default"
    assert status(p) == {"kind": "oidc", "subject": "oidc:default", "username": None}
    assert ours(p) == p


@pytest.mark.parametrize(
    ("subject", "username"), [("auth0|1", None), ("preferred_username:sam", "sam")]
)
def test_any_other_jwt_keeps_its_subject(subject, username):
    p = Principal("oidc", subject, username)
    assert ours(p) == p
    assert subject_of(p) == subject
    assert opener(p) == {"kind": "oidc", "username": username}


@pytest.mark.parametrize(
    ("claims", "path", "held"),
    [
        ({"roles": ["mcp"]}, "roles", ("mcp",)),
        ({"realm_access": {"roles": ["a", "b"]}}, "realm_access.roles", ("a", "b")),
        ({}, "roles", ()),
        ({"roles": "mcp"}, "roles", ()),  # a string is not a list
        ({"roles": ["mcp", 3, None]}, "roles", ("mcp",)),  # non-strings dropped
        ({"realm_access": ["x"]}, "realm_access.roles", ()),  # walk hits a list
    ],
)
def test_roles_in_reads_a_dotted_path_and_nothing_else(claims, path, held):
    assert roles_in(claims, path) == held
