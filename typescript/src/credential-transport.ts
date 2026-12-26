export const INSECURE_TRANSPORT_MESSAGE =
  "refusing to send a provider key over a plaintext connection to a non-loopback host; connect with TLS";

/** Check an unbracketed host without resolving it. */
export function isLoopback(host: string): boolean {
  if (host === "localhost" || host === "::1") return true;
  const octets = host.split(".");
  return (
    octets.length === 4 &&
    octets.every((octet) => /^\d+$/.test(octet) && Number(octet) >= 0 && Number(octet) <= 255) &&
    octets[0] === "127"
  );
}
