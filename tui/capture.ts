// Headless screen capture: runs the app in a test terminal against the live
// API and prints each view as text. `node tui/capture.ts [columns] [rows]`.
import { createTestApp } from "tui";
import { options, ui, VIEWS } from "./app.ts";
import { pollEvents, pollSnapshots, pollBilling, tailState, store } from "./api.ts";
import { derive } from "./derive.ts";

declare const process: { argv: string[]; exit: (code?: number) => never };

const columns = Number(process.argv[2] || 120);
const rows = Number(process.argv[3] || 40);
const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));

const app = createTestApp({ ...options, columns, rows });
ui.stop = () => {};

await pollEvents(() => {});
await pollSnapshots(() => {});
await pollBilling(() => {});
ui.S = derive(store.events, store.snapshots);

const draw = () => {
	ui.frame?.redraw(); // settle() only paints a frame marked dirty
	app.settle();
};

for (const [i, name] of VIEWS.entries()) {
	ui.view = i;
	draw();
	if (name === "agents") {
		app.press("down"); // highlight the first real agent so its transcript loads
		draw();
		const started = Date.now();
		while (tailState().state === "loading" && Date.now() - started < 30000) await wait(250);
	}
	draw();
	console.log(`\n=== view ${i + 1}: ${name} (${columns}x${rows}) ===`);
	console.log(app.screen().join("\n"));
}

console.log(`\ntail state: ${tailState().state}, items: ${tailState().items.length}`);
process.exit(0);
