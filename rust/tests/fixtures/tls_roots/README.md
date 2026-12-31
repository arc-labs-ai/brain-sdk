# TLS root fixtures

Self-signed P-256 CA certificates used by the additional-root PEM tests in
`src/client.rs`. They are never trusted by anything outside those tests, and
their private keys were discarded at generation.

Generated with OpenSSL 3.5:

```bash
for n in a b; do
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes \
    -keyout "$TMP/$n.key" -subj "/CN=brain-sdk test root $n" -days 36500 \
    -addext basicConstraints=critical,CA:TRUE -addext keyUsage=critical,keyCertSign \
    -out root_$n.pem
done
openssl pkey -in "$TMP/a.key" -pubout -out root_a_public_key.pem
```

`root_a_public_key.pem` is a non-certificate PEM block (`PUBLIC KEY`).
