// zerosearch terminal dashboard — read-only mirror of frontend/static (web UI).
// Run: `pnpm dash` or `node tui/main.ts` (Node 24+). API base: ZEROSEARCH_API env.
import { runApp } from "tui";
import { options, ui, start } from "./app.ts";

const app = runApp(options);
ui.stop = () => app.stop();
start();
