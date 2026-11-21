import assert from "node:assert/strict";
import { once } from "node:events";
import { createServer } from "node:http";
import test from "node:test";
import { forwardLoopback } from "./contributor-loopback.mjs";

test("the relay preserves the browser Host and signed request target", async (t) => {
  const upstream = createServer((request, response) => {
    response.end(
      JSON.stringify({ host: request.headers.host, path: request.url }),
    );
  });
  upstream.listen(0, "127.0.0.1");
  t.after(() => upstream.closeAllConnections());
  t.after(() => upstream.close());
  await once(upstream, "listening");
  const relay = forwardLoopback(0, "127.0.0.1", upstream.address().port);
  t.after(() => relay.close());
  await once(relay, "listening");

  const path = "/bucket/file%2Bname?X-Amz-Signature=abc123";
  const host = `127.0.0.1:${relay.address().port}`;
  const response = await fetch(`http://${host}${path}`, {
    signal: AbortSignal.timeout(5000),
  });

  assert.deepEqual(await response.json(), { host, path });
});
