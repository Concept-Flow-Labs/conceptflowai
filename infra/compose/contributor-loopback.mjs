import { connect, createServer } from "node:net";
import { fileURLToPath } from "node:url";

export function forwardLoopback(port, host, targetPort) {
  return createServer((client) => {
    const upstream = connect({ host, port: targetPort });
    client.on("error", () => upstream.destroy());
    upstream.on("error", () => client.destroy());
    client.pipe(upstream).pipe(client);
  }).listen(port, "127.0.0.1");
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  forwardLoopback(Number(process.env.CFA_DEV_KEYCLOAK_PORT), "keycloak", 8080);
  forwardLoopback(
    Number(process.env.CFA_DEV_OBJECTSTORE_PORT),
    "objectstore",
    9000,
  );
}
