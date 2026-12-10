import { FrameChannel } from "../../src/transport.js";
import { fromCbor } from "../../src/wire/cbor.js";
import { decodeRequest, encodeResponse, type CallOptions } from "../../src/wire/envelope.js";
import { FLAG_EOS, type Frame } from "../../src/wire/frame.js";
import { Opcode } from "../../src/wire/opcode.js";

const connectionOpcodes = new Set<number>([
  Opcode.Hello,
  Opcode.Auth,
  Opcode.Welcome,
  Opcode.AuthOk,
  Opcode.Ping,
  Opcode.Pong,
  Opcode.ServerPing,
  Opcode.ClientPong,
  Opcode.CancelStream,
  Opcode.CancelStreamAck,
  Opcode.Bye,
]);

export class MockFrames extends FrameChannel {
  private readonly operations = new Map<number, number>();

  override async read(): Promise<Frame & { options?: CallOptions }> {
    const frame = await super.read();
    if (connectionOpcodes.has(frame.opcode)) return frame;
    const { body, options } = decodeRequest(frame.payload);
    this.operations.set(frame.streamId, frame.opcode);
    if (frame.opcode === Opcode.SubscribeReq) {
      await this.write({
        opcode: Opcode.SubscribeEvent,
        flags: 0,
        streamId: frame.streamId,
        payload: new Uint8Array(),
      });
    }
    return { ...frame, payload: body, options };
  }

  override write(frame: Frame): Promise<void> {
    const op = this.operations.get(frame.streamId);
    if (op === undefined || connectionOpcodes.has(frame.opcode)) return super.write(frame);
    const serverRequestId = BigInt(frame.streamId);
    const code =
      frame.opcode === Opcode.Error
        ? Number((fromCbor(frame.payload, true) as Map<string, unknown>).get("code"))
        : undefined;
    if ((frame.flags & FLAG_EOS) !== 0 || frame.opcode === Opcode.SubscribeEvent)
      this.operations.delete(frame.streamId);
    return super.write({
      ...frame,
      payload: encodeResponse(
        {
          serverRequestId,
          receipt: {
            op,
            serverRequestId,
            replayed: false,
            stagesUs: new Map(),
            totalUs: 1n,
            outcome: code === undefined ? { kind: "ok" } : { kind: "refused", code },
          },
        },
        frame.payload,
      ),
    });
  }
}
