"""Delegation parity: the delegable set this SDK reports must be the engine's.

The engine decides which capability bits may cross a delegation hop; this SDK
only reports that decision. A disagreement is this SDK being wrong, and it is
not a quiet wrongness: the engine refuses a grant naming a non-delegable bit
outright, so an SDK that over-reports turns every delegated op into a denial,
and one that under-reports silently drops a capability the caller asked for.

The engine's values are transcribed below from
``brain/crates/brain-metadata/src/tables/api_keys.rs`` (``pub mod permissions``)
rather than imported, because no Python process can load the engine. They are
pinned literals on purpose: deriving both sides from the same expression would
agree with itself no matter which side moved.
"""

from __future__ import annotations

from brain_db_sdk.wire.types import Permissions

ENGINE_ENCODE = 1 << 0
ENGINE_RECALL = 1 << 1
ENGINE_FORGET = 1 << 2
ENGINE_LINK = 1 << 3
ENGINE_SCHEMA_UPLOAD = 1 << 4
ENGINE_ADMIN = 1 << 5
ENGINE_ACT_AS = 1 << 6
ENGINE_LLM_CREDENTIAL = 1 << 7
ENGINE_RESOLVE = 1 << 8
ENGINE_INTROSPECT = 1 << 9
ENGINE_SCHEMA_ADMIN = 1 << 10
ENGINE_MAINTENANCE = 1 << 11

ENGINE_ALL = (
    ENGINE_ENCODE
    | ENGINE_RECALL
    | ENGINE_FORGET
    | ENGINE_LINK
    | ENGINE_SCHEMA_UPLOAD
    | ENGINE_ADMIN
    | ENGINE_ACT_AS
    | ENGINE_LLM_CREDENTIAL
    | ENGINE_RESOLVE
    | ENGINE_INTROSPECT
    | ENGINE_SCHEMA_ADMIN
    | ENGINE_MAINTENANCE
)
ENGINE_NON_DELEGABLE = ENGINE_ADMIN | ENGINE_ACT_AS | ENGINE_LLM_CREDENTIAL
ENGINE_DELEGABLE = (
    ENGINE_ENCODE
    | ENGINE_RECALL
    | ENGINE_FORGET
    | ENGINE_LINK
    | ENGINE_SCHEMA_UPLOAD
    | ENGINE_RESOLVE
    | ENGINE_INTROSPECT
    | ENGINE_SCHEMA_ADMIN
    | ENGINE_MAINTENANCE
)


def test_every_bit_value_and_delegability_match_the_engine() -> None:
    bits = [
        ("ENCODE", Permissions.ENCODE, ENGINE_ENCODE, True),
        ("RECALL", Permissions.RECALL, ENGINE_RECALL, True),
        ("FORGET", Permissions.FORGET, ENGINE_FORGET, True),
        ("LINK", Permissions.LINK, ENGINE_LINK, True),
        ("SCHEMA_UPLOAD", Permissions.SCHEMA_UPLOAD, ENGINE_SCHEMA_UPLOAD, True),
        ("ADMIN", Permissions.ADMIN, ENGINE_ADMIN, False),
        ("ACT_AS", Permissions.ACT_AS, ENGINE_ACT_AS, False),
        ("LLM_CREDENTIAL", Permissions.LLM_CREDENTIAL, ENGINE_LLM_CREDENTIAL, False),
        ("RESOLVE", Permissions.RESOLVE, ENGINE_RESOLVE, True),
        ("INTROSPECT", Permissions.INTROSPECT, ENGINE_INTROSPECT, True),
        ("SCHEMA_ADMIN", Permissions.SCHEMA_ADMIN, ENGINE_SCHEMA_ADMIN, True),
        ("MAINTENANCE", Permissions.MAINTENANCE, ENGINE_MAINTENANCE, True),
    ]
    for name, bit, engine_bit, delegable in bits:
        assert bit == engine_bit, name
        assert bool(Permissions.DELEGABLE & bit) == delegable, name
        assert bool(Permissions.NON_DELEGABLE & bit) == (not delegable), name
        expected = engine_bit if delegable else 0
        assert Permissions.delegated(Permissions.ALL, bit) == expected, name
        assert Permissions.delegated(bit, Permissions.ALL) == expected, name


def test_bundles_match_the_engine() -> None:
    assert Permissions.STANDARD_SPACE == 0x000F
    assert Permissions.READ_ONLY == 0x0202
    assert Permissions.READ_WRITE == 0x021F
    assert Permissions.FULL == 0x0EBF


def test_all_is_the_union_of_every_declared_bit() -> None:
    assert Permissions.ALL == ENGINE_ALL


def test_the_non_delegable_set_is_the_engine_s() -> None:
    assert Permissions.NON_DELEGABLE == ENGINE_NON_DELEGABLE


def test_the_delegable_set_is_the_engine_s() -> None:
    assert Permissions.DELEGABLE == ENGINE_DELEGABLE
    assert Permissions.DELEGABLE == Permissions.ALL & ~Permissions.NON_DELEGABLE
    assert Permissions.DELEGABLE & Permissions.NON_DELEGABLE == 0
    assert Permissions.DELEGABLE | Permissions.NON_DELEGABLE == Permissions.ALL


def test_a_delegation_that_names_nothing_receives_nothing() -> None:
    assert Permissions.delegated(Permissions.ALL, 0) == 0


def test_a_delegate_never_exceeds_its_delegator() -> None:
    assert (
        Permissions.delegated(Permissions.STANDARD_SPACE, Permissions.ALL)
        == Permissions.STANDARD_SPACE
    )
    assert Permissions.delegated(0, Permissions.ALL) == 0


def test_a_non_delegable_bit_never_survives_a_hop() -> None:
    hop1 = Permissions.delegated(Permissions.ALL, Permissions.ALL)
    assert hop1 & Permissions.NON_DELEGABLE == 0
    assert Permissions.delegated(hop1, Permissions.ALL) & Permissions.NON_DELEGABLE == 0


def test_the_standard_space_set_is_delegable_in_full() -> None:
    assert Permissions.STANDARD_SPACE & ~Permissions.DELEGABLE == 0
    assert (
        Permissions.delegated(Permissions.ALL, Permissions.STANDARD_SPACE)
        == Permissions.STANDARD_SPACE
    )
