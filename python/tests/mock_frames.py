"""Frame adapters for scripted servers speaking the operation envelope contract."""

from dataclasses import replace
from weakref import WeakKeyDictionary

from brain_db_sdk.transport import read_frame as read_wire_frame
from brain_db_sdk.transport import write_frame as write_wire_frame
from brain_db_sdk.wire.envelope import Receipt, ReceiptOutcome, ResponseEnvelope
from brain_db_sdk.wire.envelope import decode_request, encode_response
from brain_db_sdk.wire.frame import FLAG_EOS, Frame
from brain_db_sdk.wire.opcode import Opcode
from brain_db_sdk.wire.types import ErrorResponse, decode_payload

_CONNECTION = {
    Opcode.HELLO,
    Opcode.WELCOME,
    Opcode.AUTH,
    Opcode.AUTH_OK,
    Opcode.PING,
    Opcode.PONG,
    Opcode.CLIENT_PONG,
    Opcode.SERVER_PING,
    Opcode.CANCEL_STREAM,
    Opcode.CANCEL_STREAM_ACK,
    Opcode.BYE,
}


class OperationFrames:
    def __init__(self):
        self.ops = {}
        self.options = {}

    def request(self, frame, *, raw=False):
        if frame.opcode in _CONNECTION:
            return frame
        self.ops[frame.stream_id] = frame.opcode
        if raw:
            return frame
        options, body = decode_request(frame.payload)
        self.options[frame.stream_id] = options
        return replace(frame, payload=body)

    def response(self, frame):
        op = self.ops.get(frame.stream_id)
        if op is None or frame.opcode in _CONNECTION:
            return frame
        outcome = ReceiptOutcome("ok")
        if frame.opcode == Opcode.ERROR:
            code = decode_payload(ErrorResponse, frame.payload).code
            outcome = ReceiptOutcome("refused", code)
        receipt = Receipt(op, frame.stream_id, False, {}, 1, outcome)
        envelope = ResponseEnvelope(frame.stream_id, receipt)
        if frame.flags & FLAG_EOS or frame.opcode == Opcode.SUBSCRIBE_EVENT:
            del self.ops[frame.stream_id]
            self.options.pop(frame.stream_id, None)
        return replace(frame, payload=encode_response(envelope, frame.payload))


_connections = WeakKeyDictionary()


def read_frame(sock, buf, *, raw=False):
    frame = read_wire_frame(sock, buf)
    state = _connections.setdefault(sock, OperationFrames())
    request = state.request(frame, raw=raw)
    if frame.opcode == Opcode.SUBSCRIBE_REQ:
        opening = Frame(int(Opcode.SUBSCRIBE_EVENT), 0, frame.stream_id, b"")
        write_wire_frame(sock, state.response(opening))
    return request


def write_frame(sock, frame):
    state = _connections.get(sock)
    write_wire_frame(sock, frame if state is None else state.response(frame))
