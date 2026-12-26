// Server entry: `npm start`. Refuses to start on missing or unsatisfiable configuration.
import { ConfigError } from "./config.js";
import { startServer } from "./server.js";

try {
  startServer(process.env);
  process.stderr.write("marketing-comms-ts listening\n");
} catch (e) {
  if (e instanceof ConfigError) {
    process.stderr.write(`refusing to start: ${e.message}\n`);
    process.exit(1);
  }
  throw e;
}
