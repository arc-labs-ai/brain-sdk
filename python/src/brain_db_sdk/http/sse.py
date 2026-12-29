"""The change feed over Server-Sent Events.

:class:`Subscription` is iterated, which is what a Python caller expects and
what makes ``for item in sub:`` the whole loop. The wire client's subscription
is drained with ``next()``; here the iterator protocol IS that, so moving
between the two tiers rewrites the construction and not the loop.

Unsubscribing is closing the subscription — the edge tears the Brain-side
subscription down when the HTTP response closes. Use it as a context manager
and that happens on the way out, including on an exception.

Zero third-party dependencies, like the rest of this tier.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import dataclass
from http.client import HTTPException, HTTPResponse
from typing import Any, Optional, Union

from .errors import BrainHttpError
from .metadata import REQUEST_ID_HEADER, HttpReceipt, parse_receipt, parse_request_id
from .types import (
    ForgottenEvent,
    LaggedEvent,
    LifecycleEvent,
    LiveLaggedEvent,
    RestoredEvent,
    SubscriptionClosed,
    SubscriptionEvent,
    SupersededEvent,
)


@dataclass(frozen=True)
class SubscriptionReceipt:
    """Receipt for opening a change feed."""

    server_request_id: int | None
    receipt: HttpReceipt


class SubscriptionDecodeError(BrainHttpError):
    """A malformed event ended the feed."""

    def __init__(self, detail: str) -> None:
        super().__init__(0, "protocol", f"decode subscription frame: {detail}")


FeedItem = Union[
    SubscriptionEvent,
    LifecycleEvent,
    LaggedEvent,
    LiveLaggedEvent,
    SupersededEvent,
    RestoredEvent,
    ForgottenEvent,
    SubscriptionClosed,
    SubscriptionReceipt,
]


_JOURNAL_FRAMES = {
    "live_lagged": LiveLaggedEvent,
    "superseded": SupersededEvent,
    "restored": RestoredEvent,
    "forgotten": ForgottenEvent,
}


@dataclass
class _Frame:
    """One dispatched SSE frame, before it is decoded."""

    event: Optional[str]
    data: str
    cursor: str | None


class Subscription:
    """A live change feed.

    Holds the HTTP response open, so a caller that stops iterating
    backpressures the edge — which backpressures Brain — rather than letting
    events pile up unbounded.
    """

    def __init__(self, response: HTTPResponse) -> None:
        self._resp = response
        self.server_request_id = parse_request_id(response.headers.get(REQUEST_ID_HEADER))
        self._buf = b""
        self._event: Optional[str] = None
        self._data: list[str] = []
        self._frame_id: str | None = None
        self._last_id: str | None = None
        self._closed = False

    @property
    def last_event_id(self) -> Optional[str]:
        """The latest delivered opaque cursor to send in Last-Event-ID."""
        return self._last_id

    def close(self) -> None:
        """Close the feed. The edge unsubscribes from Brain when this lands."""
        if not self._closed:
            self._closed = True
            self._resp.close()

    def __enter__(self) -> Subscription:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def __iter__(self) -> Iterator[FeedItem]:
        return self

    def __next__(self) -> FeedItem:
        if self._closed:
            raise StopIteration
        delivered = False
        try:
            while not self._closed:
                frame = self._take_frame()
                if frame is not None:
                    item = self._decode(frame)
                    if frame.cursor is not None:
                        self._last_id = frame.cursor
                    if isinstance(item, SubscriptionClosed):
                        if item.final_cursor is not None:
                            self._last_id = item.final_cursor
                        self.close()
                    delivered = True
                    return item
                chunk = self._resp.read1(4096)
                if not chunk:
                    if self._buf or self._data:
                        raise SubscriptionDecodeError("incomplete SSE frame")
                    break
                self._buf += chunk
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            raise SubscriptionDecodeError(str(exc)) from exc
        except (HTTPException, OSError) as exc:
            raise BrainHttpError(0, "transport", f"read subscription: {exc}") from exc
        finally:
            if not delivered:
                self.close()
        raise StopIteration

    def _take_frame(self) -> Optional[_Frame]:
        """Pull one complete frame out of the buffer, if there is one."""
        while b"\n" in self._buf:
            raw, self._buf = self._buf.split(b"\n", 1)
            # `\r\n` is as legal as `\n`; servers and proxies differ.
            line = raw.rstrip(b"\r").decode("utf-8")

            if not line:
                # Blank line dispatches the frame.
                if not self._data:
                    # A keep-alive comment produces no data; nothing to
                    # dispatch, keep reading.
                    self._event = None
                    self._frame_id = None
                    continue
                frame = _Frame(self._event, "\n".join(self._data), self._frame_id)
                self._event = None
                self._data = []
                self._frame_id = None
                return frame

            # A comment — the keep-alive the edge sends on an idle feed.
            if line.startswith(":"):
                continue

            field, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if field == "event":
                self._event = value
            elif field == "id":
                if "\x00" in value:
                    raise ValueError("invalid SSE cursor")
                self._frame_id = value
            elif field == "data":
                self._data.append(value)
            # `retry` and anything unknown are ignored, per the SSE spec.
        return None

    def _decode(self, frame: _Frame) -> FeedItem:
        payload: dict[str, Any] = json.loads(frame.data)
        if not isinstance(payload, dict):
            raise TypeError("expected an SSE data object")
        if frame.event == "receipt":
            return SubscriptionReceipt(self.server_request_id, parse_receipt(payload["receipt"]))
        if frame.event == "closed":
            return SubscriptionClosed.from_dict(payload)
        if frame.event in ("lifecycle", "lagged"):
            if not frame.cursor:
                raise ValueError("missing SSE cursor")
            if frame.event == "lifecycle":
                return LifecycleEvent.from_dict(payload, frame.cursor)
            return LaggedEvent.from_dict(payload, frame.cursor)
        if frame.event is not None and (decoder := _JOURNAL_FRAMES.get(frame.event)):
            if not frame.cursor:
                raise ValueError(f"{frame.event}: missing SSE cursor")
            try:
                return decoder.from_dict(payload, frame.cursor)
            except ValueError as exc:
                raise ValueError(f"{frame.event}: {exc}") from exc
        return SubscriptionEvent.from_dict(payload)
