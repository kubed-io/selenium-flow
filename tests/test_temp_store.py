"""Temp secrets' store: records with a sliding expiry, generations, an optional seal.

`TempStore` over `FlakyKeys` and a `Clock`, the body `parse` reads and the key
`read_key` reads. No value is ever listed, logged, stored in the clear under a
key, or quoted in a refusal.
"""

import base64
import json
import logging

import pytest

from kubed.selenium_flow.config import TempKeyEnv, TempKeyFile
from kubed.selenium_flow.temp_secrets import UNSEALED, TempStore, parse, read_key

from .fakes import Clock, FlakyKeys

pytestmark = pytest.mark.unit

A = "https://app.example.com"
KEY = bytes(range(32))
RECORD = "sf:secrets:temp:a:app"


def store(clock, *, key=None, engine="memory", redis_auth=False, keys=None):
    return TempStore(
        keys if keys is not None else FlakyKeys(clock),
        engine=engine,
        prefix="sf:secrets:",
        key=key,
        redis_auth=redis_auth,
        clock=clock,
    )


def new(name="app", **over):
    return parse(
        {
            "name": name,
            "keys": {"password": "hunter2-value"},
            "allowed_urls": [A],
            **over,
        }
    )


def test_an_added_secret_lists_without_its_value_and_reads_live():
    clock = Clock()
    temp = store(clock)
    assert temp.add("a", new()) is True
    entry = temp.entry("a", "app")
    assert (entry["keys"], entry["allowed_urls"], entry["restricted"]) == (
        ["password"],
        [A],
        True,
    )
    assert (entry["temp"], entry["ttl"], entry["encrypted"]) == (True, 86400, False)
    assert entry["expires_at"] == int(clock.now) + 86400
    assert entry["origins"] == [{"source": "temp", "location": "a"}]
    assert entry["key_sources"] == {"password": {"from": "temp"}}
    assert "hunter2-value" not in json.dumps(entry)
    assert (temp.names("a"), temp.names("b")) == (["app"], [])
    assert temp.value("a", "app", "password") == "hunter2-value"


def test_a_second_add_in_the_same_scope_is_refused():
    temp = store(Clock())
    assert temp.add("a", new()) and temp.add("a", new()) is False
    assert temp.add("b", new())


def test_a_secret_unused_past_its_ttl_is_gone():
    clock = Clock()
    temp = store(clock)
    temp.add("a", new(ttl=3600))
    clock.now += 3600
    assert temp.names("a") == [] and temp.entry("a", "app") is None
    assert temp.value("a", "app", "password") is None and temp.held("a") == (0, None)


def test_a_use_slides_the_expiry_and_moves_no_token_or_stamp():
    clock = Clock()
    temp = store(clock)
    temp.add("a", new(ttl=3600))
    token, stamp = temp.token("a"), temp.stamp("a", "app")
    clock.now += 3000
    temp.used("a", "app")
    clock.now += 3000
    assert temp.entry("a", "app")["expires_at"] == int(clock.now) + 600
    assert (temp.token("a"), temp.stamp("a", "app")) == (token, stamp)


def test_a_secret_used_past_max_ttl_after_its_add_still_lists():
    clock = Clock()
    temp = store(clock)
    temp.add("a", new(ttl=86400))
    for _ in range(100):
        clock.now += 80_000
        temp.used("a", "app")
    assert temp.names("a") == ["app"]
    assert temp.held("a")[0] == 1
    assert temp.scopes() == ["a"]


def test_add_delete_and_move_move_the_tokens_of_the_scopes_they_change():
    temp = store(Clock())
    a, g, b = temp.token("a"), temp.token("global"), temp.token("b")
    temp.add("a", new())
    assert temp.token("a") != a and temp.token("global") == g
    a, g = temp.token("a"), temp.token("global")
    assert temp.move("a", "app", "global") == "moved"
    assert temp.token("a") != a and temp.token("global") != g
    g = temp.token("global")
    assert temp.delete("global", "app") and temp.token("global") != g
    assert temp.token("b") == b


def test_an_expiry_steps_the_token_once():
    clock = Clock()
    temp = store(clock)
    temp.add("a", new(ttl=3600))
    temp.entry("a", "app")  # a build sees when it expires
    before = temp.token("a")
    clock.now += 3600
    after = temp.token("a")
    assert after != before and temp.token("a") == after


def test_a_move_seals_again_for_global_keeping_the_leash_and_the_time_left():
    clock = Clock()
    keys = FlakyKeys(clock)
    temp = store(clock, key=KEY, keys=keys)
    temp.add("a", new(ttl=7200))
    sealed = json.loads(keys.get(RECORD))
    clock.now += 600
    assert temp.move("a", "app", "global") == "moved"
    raw = keys.get("sf:secrets:temp:global:app")
    moved = json.loads(raw)
    assert b"hunter2-value" not in raw
    assert moved["keys"] != sealed["keys"]
    assert (moved["version"], moved["allowed_urls"]) == (
        sealed["version"],
        sealed["allowed_urls"],
    )
    assert temp.entry("global", "app")["expires_at"] == int(clock.now) + 6600
    assert temp.value("global", "app", "password") == "hunter2-value"
    assert temp.names("a") == []


def test_a_plain_record_moves_as_it_is():
    clock = Clock()
    keys = FlakyKeys(clock)
    temp = store(clock, keys=keys)
    temp.add("a", new())
    plain = json.loads(keys.get(RECORD))["keys"]
    assert temp.move("a", "app", "global") == "moved"
    assert json.loads(keys.get("sf:secrets:temp:global:app"))["keys"] == plain


def test_a_sealed_value_copied_into_another_scope_is_refused():
    clock = Clock()
    keys = FlakyKeys(clock)
    temp = store(clock, key=KEY, keys=keys)
    temp.add("a", new())
    for other in ("sf:secrets:temp:b:app", "sf:secrets:temp:global:app"):
        keys.set(other, keys.get(RECORD), ex=3600)
    for scope in ("b", "global"):
        assert temp.entry(scope, "app")["refused"] == UNSEALED
        assert temp.value(scope, "app", "password") is None
    assert temp.value("a", "app", "password") == "hunter2-value"


def test_a_move_onto_a_held_name_of_nothing_or_that_will_not_open_says_so():
    clock = Clock()
    keys = FlakyKeys(clock)
    store(clock, key=KEY, keys=keys).add("a", new("sealed"))
    temp = store(clock, key=bytes(32), keys=keys)
    temp.add("a", new())
    temp.add("global", new())
    assert temp.move("a", "app", "global") == "taken" and temp.names("a") == [
        "app",
        "sealed",
    ]
    assert temp.move("a", "nope", "global") == "absent"
    assert temp.move("a", "sealed", "global") == "unsealed"
    assert "sealed" in temp.names("a") and "sealed" not in temp.names("global")


def test_with_a_key_the_stored_bytes_lack_the_value():
    clock = Clock()
    keys = FlakyKeys(clock)
    temp = store(clock, key=KEY, keys=keys)
    temp.add("a", new())
    assert b"hunter2-value" not in keys.get(RECORD)
    assert temp.entry("a", "app")["encrypted"] is True
    assert temp.value("a", "app", "password") == "hunter2-value"


def test_with_no_key_the_value_round_trips_and_plain_redis_warns():
    temp = store(Clock(), engine="redis")
    temp.add("a", new())
    assert temp.value("a", "app", "password") == "hunter2-value"
    assert temp.flag() == {
        "engine": "redis",
        "encrypted": False,
        "warn_plaintext": True,
    }


@pytest.mark.parametrize(
    ("engine", "key", "auth"),
    [("redis", None, True), ("memory", None, False), ("redis", KEY, False)],
)
def test_redis_auth_a_key_or_the_memory_engine_never_warns(engine, key, auth):
    assert (
        store(Clock(), engine=engine, key=key, redis_auth=auth).flag()["warn_plaintext"]
        is False
    )


@pytest.mark.parametrize("other", [bytes(32), None])
def test_a_wrong_key_or_none_refuses_a_sealed_secret(other):
    clock = Clock()
    keys = FlakyKeys(clock)
    store(clock, key=KEY, keys=keys).add("a", new())
    temp = store(clock, key=other, keys=keys)
    assert temp.entry("a", "app")["refused"] == UNSEALED
    assert temp.value("a", "app", "password") is None


def test_a_sealed_record_with_a_widened_leash_is_refused():
    clock = Clock()
    keys = FlakyKeys(clock)
    temp = store(clock, key=KEY, keys=keys)
    temp.add("a", new())
    record = json.loads(keys.get(RECORD))
    record["allowed_urls"] = sorted([A, "https://evil.example.com"])
    keys.set(RECORD, json.dumps(record), ex=3600)
    assert temp.entry("a", "app")["refused"] == UNSEALED
    assert temp.value("a", "app", "password") is None


def test_a_plain_record_is_served_after_a_key_is_set():
    clock = Clock()
    keys = FlakyKeys(clock)
    store(clock, keys=keys).add("a", new())
    later = store(clock, key=KEY, keys=keys)
    entry = later.entry("a", "app")
    assert entry["encrypted"] is False and "refused" not in entry
    assert later.value("a", "app", "password") == "hunter2-value"


@pytest.mark.parametrize(
    "call",
    [
        lambda t: t.token("a"),
        lambda t: t.value("a", "app", "password"),
        lambda t: t.used("a", "app"),
        lambda t: t.held("a"),
    ],
)
def test_a_store_that_fails_raises_and_never_answers_empty(call):
    clock = Clock()
    keys = FlakyKeys(clock)
    temp = store(clock, keys=keys)
    temp.add("a", new())
    keys.down = True
    with pytest.raises(ConnectionError):
        call(temp)


def test_held_counts_every_record_and_gives_the_latest_expiry():
    clock = Clock()
    temp = store(clock)
    temp.add("a", new("one", ttl=3600))
    temp.add("a", new("two", ttl=7200))
    temp.add("b", new())
    temp.add("global", new())
    assert temp.held("a") == (2, clock.now + 7200)
    assert temp.scopes() == ["a", "b"]
    clock.now += 86400
    assert temp.held("a") == (0, None) and temp.scopes() == []


def test_a_workspace_write_or_use_retains_it_and_a_global_one_retains_nothing():
    retained = []
    temp = store(Clock())
    temp.retained = retained.append
    temp.add("a", new())
    temp.used("a", "app")
    temp.move("a", "app", "global")
    temp.used("global", "app")
    temp.add("b", new())
    temp.delete("b", "app")
    assert retained == ["a", "a", "a", "b", "b"]


def test_an_unbound_store_lists_nothing_and_refuses_writes():
    temp = TempStore(engine="redis", prefix="sf:secrets:")
    assert not temp.bound and temp.names("global") == []
    assert temp.token("global") == temp.token("global")
    with pytest.raises(RuntimeError, match="bound when serving starts"):
        temp.add("global", new())


def test_nothing_the_store_does_logs_a_value(caplog):
    caplog.set_level(logging.DEBUG)
    clock = Clock()
    keys = FlakyKeys(clock)
    temp = store(clock, key=KEY, keys=keys)
    temp.add("a", new())
    temp.used("a", "app")
    temp.value("a", "app", "password")
    temp.move("a", "app", "global")
    store(clock, key=bytes(32), keys=keys).entry("global", "app")
    assert "hunter2-value" not in caplog.text


@pytest.mark.parametrize(
    ("body", "says"),
    [
        ([], "is a JSON object with name, keys and allowed_urls"),
        (
            {
                "name": "app",
                "keys": {"p": "hunter2"},
                "allowed_urls": [A],
                "scope": "x",
            },
            "`scope` is not a field of a temp secret",
        ),
        (
            {"name": "../app", "keys": {"p": "hunter2"}, "allowed_urls": [A]},
            "secret name",
        ),
        ({"name": "app", "keys": {}, "allowed_urls": [A]}, "`keys` names no key"),
        (
            {"name": "app", "keys": {"_p": "hunter2"}, "allowed_urls": [A]},
            "cannot be empty or start with _",
        ),
        (
            {"name": "app", "keys": {"p": ""}, "allowed_urls": [A]},
            "key `p` has no value",
        ),
        (
            {"name": "app", "keys": {"p": 12345}, "allowed_urls": [A]},
            "key `p` has no value",
        ),
        # UTF-8 cannot hold a lone surrogate: sealing it would raise an error that quotes it.
        (
            {"name": "app", "keys": {"p": "hunter2\ud800"}, "allowed_urls": [A]},
            "key `p` has no value",
        ),
        (
            {"name": "app", "keys": {"p": "hunter2"}, "allowed_urls": []},
            "`allowed_urls` names no site",
        ),
        (
            {
                "name": "app",
                "keys": {"p": "hunter2"},
                "allowed_urls": ["https://u:hunter2@app.example.com/x"],
            },
            "is not a bare origin",
        ),
        (
            {"name": "app", "keys": {"p": "hunter2"}, "allowed_urls": [A], "ttl": 60},
            "`ttl` is a whole number",
        ),
        (
            {"name": "app", "keys": {"p": "hunter2"}, "allowed_urls": [A], "ttl": True},
            "`ttl` is a whole number",
        ),
        (
            {
                "name": "app",
                "keys": {"p": "hunter2"},
                "allowed_urls": [A],
                "description": 7,
            },
            "`description` is text",
        ),
    ],
)
def test_a_body_the_server_cannot_keep_is_refused_quoting_no_value(body, says):
    with pytest.raises(ValueError) as refused:
        parse(body)
    assert says in str(refused.value) and "hunter2" not in str(refused.value)


def test_a_body_is_read_with_its_defaults():
    got = parse(
        {
            "name": "app",
            "keys": {"p": "v"},
            "allowed_urls": ["https://B.example.com/", A, A],
        }
    )
    assert (got.description, got.ttl) == ("", 86400)
    assert got.allowed_urls == [A, "https://b.example.com"]


def short_file(p):
    (p / "k").write_text("c2hvcnQ=")  # base64 of 5 bytes
    return TempKeyFile(file=str(p / "k")), {}


@pytest.mark.parametrize(
    ("make", "names"),
    [
        (
            lambda p: (TempKeyFile(file=str(p / "missing")), {}),
            "the file {p}/missing cannot be read (FileNotFoundError)",
        ),
        (short_file, "the key in file {p}/k is not base64 of 32 bytes"),
        (lambda p: (TempKeyEnv(env="TEMP_KEY"), {}), "env TEMP_KEY is not set"),
        (
            lambda p: (TempKeyEnv(env="TEMP_KEY"), {"TEMP_KEY": "c2hvcnQ="}),
            "the key in env TEMP_KEY is not base64 of 32 bytes",
        ),
    ],
)
def test_a_bad_key_is_refused_naming_its_source_never_its_content(
    tmp_path, make, names
):
    ref, environ = make(tmp_path)
    with pytest.raises(ValueError) as refused:
        read_key(ref, environ)
    assert str(refused.value) == "secrets.temp.key: " + names.format(p=tmp_path)
    assert "c2hvcnQ" not in str(refused.value)


def test_a_good_key_is_its_32_bytes_and_none_is_none():
    good = base64.b64encode(KEY).decode()
    assert read_key(TempKeyEnv(env="TEMP_KEY"), {"TEMP_KEY": good + "\n"}) == KEY
    assert read_key(None, {}) is None
