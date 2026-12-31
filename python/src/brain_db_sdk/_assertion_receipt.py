"""Values shared by native and HTTP assertion receipt decoders."""

import re
from typing import Literal, NewType, TypedDict, TypeVar, get_args

FactFieldPath = NewType("FactFieldPath", str)

_INDEX = r"0|[1-9][0-9]*"
_PATH = re.compile(
    rf"facts\[({_INDEX})\](?:"
    r"\.(?:id|quote|polarity|modality|recurrence|basis|speech_act|holding)"
    r"|\.predicate(?:\.(?:base_form|definition|text|symmetric|known))?"
    r"|\.property(?:\.(?:name|values|known))?"
    r"|\.time(?:\.(?:value|precision|anchor|quote|rule|approximate))?"
    r"|\.value_time(?:\.(?:value|precision|quote|rule|approximate))?"
    r"|\.source(?:\.(?:who|relayed_by))?"
    rf"|\.roles(?:\[({_INDEX})\](?:\.(?:role|quote|value|name|description|kind|ref|holder|class"
    r"|quantity|flag|known|identity|members|same_as))?)?"
    rf"|\.circumstances(?:\[({_INDEX})\](?:\.(?:kind|quote|value|quantity))?)?"
    rf"|\.links(?:\[({_INDEX})\](?:\.(?:relation|target))?)?"
    r")?"
)


def decode_fact_field_path(value: object) -> FactFieldPath:
    """Read a bounded location in a compose response."""
    match = _PATH.fullmatch(value) if isinstance(value, str) and len(value) <= 40 else None
    if (
        match is None
        or int(match[1]) >= 512
        or any(index is not None and int(index) > 65535 for index in match.groups()[1:])
    ):
        raise ValueError("invalid compose fact field path")
    return FactFieldPath(match[0])


ComposeReason = Literal[
    "quote_not_found",
    "quote_ambiguous",
    "invalid_predicate",
    "invalid_source",
    "invalid_schema",
    "malformed_candidate",
    "malformed_citation",
    "malformed_time",
    "malformed_quantity",
    "limit_exceeded",
    "schema_mismatch",
    "invalid_slot",
    "invalid_reference",
    "duplicate_identity",
    "noun_phrase_decomposition",
    "unsourced_denial",
    "speech_act",
]


StructuralSlot = Literal[
    "subject",
    "object",
    "recipient",
    "participant",
    "content",
    "origin",
    "destination",
    "qualifiers",
    "about",
    "location",
    "time",
    "reason",
    "manner",
    "condition",
    "quantity",
]

# What kind of words refer to a filler.
ReferenceLabelView = Literal[
    "speaker",
    "addressee",
    "reader",
    "speaker_group",
    "narrator",
    "named",
    "pro_form",
    "described",
]

#: The longest relation or role words a refusal or opening record keeps, in
#: UTF-8 bytes.
MAX_REFUSED_WORDS = 255

# Unicode White_Space, the characters a refusal record never keeps at either
# end of its words.
_WHITE_SPACE = frozenset(
    "\t\n\x0b\x0c\r \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006"
    "\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
)


def decode_refused_words(value: object, name: str) -> str:
    """Read refusal or opening words: trimmed, nonblank and at most 255 bytes.

    Any other text is refused, never repaired.
    """
    if (
        not isinstance(value, str)
        or not value
        or value[0] in _WHITE_SPACE
        or value[-1] in _WHITE_SPACE
        or len(value.encode("utf-8")) > MAX_REFUSED_WORDS
    ):
        raise ValueError(f"{name} words are blank, untrimmed or longer than 255 bytes")
    return value


def _optional_words(value: object, name: str) -> str | None:
    return None if value is None else decode_refused_words(value, name)


_Variant = TypeVar("_Variant", bound=str)


def _variant(value: object, allowed: tuple[_Variant, ...], name: str) -> _Variant:
    for variant in allowed:
        if value == variant:
            return variant
    raise ValueError(f"invalid {name}")


def _closed(value: object, keys: set[str], name: str) -> dict[str, object]:
    if not isinstance(value, dict) or value.keys() != keys:
        raise ValueError(f"invalid {name} fields")
    return value


#: Why a referring role's name and description cannot designate its referent.
DesignationFailure = Literal["uncited"]
#: Why a fact's reference to another fact names none.
LinkFailure = Literal["no_window_fact", "no_prior_fact"]


class RoleRefusalDetail(TypedDict):
    """A referring role whose name or description cannot designate its referent.

    ``relation`` and ``words`` are ``None`` when the composer gave none.
    """

    kind: Literal["role"]
    relation: str | None
    slot: StructuralSlot
    label: ReferenceLabelView
    words: str | None
    cause: DesignationFailure


class LinkRefusalDetail(TypedDict):
    """A fact link naming no fact; ``relation`` is ``None`` when the composer gave none."""

    kind: Literal["link"]
    relation: str | None
    cause: LinkFailure


RefusalDetail = RoleRefusalDetail | LinkRefusalDetail


def _decode_refusal_detail(value: object) -> RefusalDetail:
    if not isinstance(value, dict):
        raise ValueError("invalid compose refusal detail")  # noqa: TRY004 - malformed wire field
    kind = value.get("kind")
    if kind == "role":
        m = _closed(value, {"kind", "relation", "slot", "label", "words", "cause"}, "role refusal")
        return RoleRefusalDetail(
            kind="role",
            relation=_optional_words(m["relation"], "refused relation"),
            slot=_variant(m["slot"], get_args(StructuralSlot), "refused role slot"),
            label=_variant(m["label"], get_args(ReferenceLabelView), "refused role label"),
            words=_optional_words(m["words"], "refused role"),
            cause=_variant(m["cause"], get_args(DesignationFailure), "designation failure"),
        )
    if kind == "link":
        m = _closed(value, {"kind", "relation", "cause"}, "link refusal")
        return LinkRefusalDetail(
            kind="link",
            relation=_optional_words(m["relation"], "refused relation"),
            cause=_variant(m["cause"], get_args(LinkFailure), "link failure"),
        )
    raise ValueError("invalid compose refusal detail kind")


class ComposeRefusal(TypedDict):
    """The typed cause and field location of a rejected fact.

    ``detail`` names what an ``invalid_reference`` refusal refused and is
    ``None`` for every other reason.
    """

    reason: ComposeReason
    path: FactFieldPath
    detail: RefusalDetail | None


def decode_compose_refusal(value: object) -> ComposeRefusal:
    """Read a rejected compose outcome whose detail agrees with its reason."""
    m = _closed(value, {"reason", "path", "detail"}, "compose refusal")
    reason: ComposeReason = _variant(m["reason"], get_args(ComposeReason), "compose refusal reason")
    detail = None if m["detail"] is None else _decode_refusal_detail(m["detail"])
    if (detail is None) == (reason == "invalid_reference"):
        raise ValueError("a refusal detail belongs to invalid_reference, and it requires one")
    return ComposeRefusal(
        reason=reason,
        path=decode_fact_field_path(m["path"]),
        detail=detail,
    )


#: The kind of key an open referent waits under.
ReferentKey = Literal["name", "description"]
#: Why placement could not place a referring role under an individual.
PlacementFailure = Literal["no_agent", "no_identity", "contradicted", "no_referent", "no_members"]


class OpenedRoleView(TypedDict):
    """One referring role a decoded fact kept open.

    ``key`` is ``None`` when the referent is kept as its words; ``words`` are
    the key's words, else the role's words, and ``None`` when it has none. A
    key always carries its words.
    """

    ordinal: int
    path: FactFieldPath
    slot: StructuralSlot
    label: ReferenceLabelView
    key: ReferentKey | None
    words: str | None
    cause: PlacementFailure


def decode_opened_role(value: object) -> OpenedRoleView:
    """Read one opened role; a key without words is refused."""
    m = _closed(value, {"ordinal", "path", "slot", "label", "key", "words", "cause"}, "opened role")
    ordinal = m["ordinal"]
    if isinstance(ordinal, bool) or not isinstance(ordinal, int) or not 0 <= ordinal < 1 << 32:
        raise ValueError("opened role ordinal must be a u32")
    key = None if m["key"] is None else _variant(m["key"], get_args(ReferentKey), "referent key")
    words = _optional_words(m["words"], "opened role")
    if key is not None and words is None:
        raise ValueError("an opened role's key has no words")
    return OpenedRoleView(
        ordinal=ordinal,
        path=decode_fact_field_path(m["path"]),
        slot=_variant(m["slot"], get_args(StructuralSlot), "opened role slot"),
        label=_variant(m["label"], get_args(ReferenceLabelView), "opened role label"),
        key=key,
        words=words,
        cause=_variant(m["cause"], get_args(PlacementFailure), "placement failure"),
    )


AdmissionDiagnosticKind = Literal[
    "stringified_field_repaired",
    "quote_normalized",
    "missing_fact_link",
    "ambiguous_fact_link",
    "self_fact_link",
    "invalid_fact_link",
    "declared_role_mismatch",
    "declared_value_mismatch",
    "missing_time_anchor",
    "unresolved_time_anchor",
    "slot_quote_not_found",
    "slot_quote_ambiguous",
    "time_invalid_edtf",
    "time_precision_mismatch",
    "time_duration_mismatch",
    "time_actual_after_created_at",
    "time_unsplit_range",
    "time_year_from_reference",
    "ungrounded_value",
    "replaced_value_denied",
    "agent_designation_ignored",
    "time_invalid_recurrence",
    "time_recurring_point",
    "same_as_malformed",
    "same_as_no_entity",
]

_REPAIR_DIAGNOSTIC_KINDS = frozenset(
    {
        "stringified_field_repaired",
        "quote_normalized",
        "slot_quote_not_found",
        "slot_quote_ambiguous",
        "time_invalid_edtf",
        "time_precision_mismatch",
        "time_duration_mismatch",
        "time_actual_after_created_at",
        "time_unsplit_range",
        "time_year_from_reference",
        "ungrounded_value",
        "replaced_value_denied",
        "agent_designation_ignored",
        "time_invalid_recurrence",
        "time_recurring_point",
        "same_as_malformed",
        "same_as_no_entity",
    }
)


def decode_diagnostic_path(kind: AdmissionDiagnosticKind, path: object) -> FactFieldPath | None:
    """Require a path for every repair diagnostic."""
    if path is None and kind not in _REPAIR_DIAGNOSTIC_KINDS:
        return None
    return decode_fact_field_path(path)
