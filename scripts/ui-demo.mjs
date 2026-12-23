// Drives the real UI in Chrome, checks the optimistic flows and saves screenshots.
// Usage: LLM_PROVIDERS=mock docker compose up -d --wait
//        npm i playwright-core && node scripts/ui-demo.mjs docs
import { chromium } from "playwright-core";
const out = process.argv[2];
const browser = await chromium.launch({ executablePath: process.env.CHROME ?? "/usr/bin/google-chrome", args: ["--no-sandbox"] });
const page = await browser.newPage({ viewport: { width: 1280, height: 760 }, colorScheme: "light" });
const errors = [];
page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
page.on("response", (r) => r.status() >= 400 && errors.push(`${r.status()} ${r.url()}`));
await page.goto(process.env.URL ?? "http://localhost:3000");
await page.getByRole("button", { name: "Create an account" }).click();
await page.getByLabel("Email").fill(`demo-${Date.now()}@example.com`);
await page.getByLabel(/^Password/).fill("a long demo password");
await page.screenshot({ path: `${out}/ui-sign-up.png` });
await page.getByRole("button", { name: "Create account" }).click();
await page.getByText("● live").waitFor({ timeout: 10000 });
console.log("live events connected");

await page.getByLabel("New task").fill("Write Python code to compute the 20th Fibonacci number");
await page.getByRole("button", { name: "Start task" }).click();
await page.getByText("Done").first().waitFor({ timeout: 20000 });
console.log("task 1 completed via queue + live update");
await page.screenshot({ path: `${out}/ui-completed.png` });

await page.getByLabel("New task").fill("Research something uncertain about dark matter");
await page.getByRole("button", { name: "Start task" }).click();
const t0 = Date.now();
await page.getByText(/Queued/).first().waitFor({ timeout: 1000 });
console.log(`optimistic row shown in ${Date.now() - t0} ms`);
await page.getByRole("region", { name: "Human review" }).waitFor({ timeout: 20000 });
console.log("escalated to human review");
await page.screenshot({ path: `${out}/ui-review.png` });

await page.getByLabel("Reviewer notes").fill("Say clearly that this is still an open question.");
const t1 = Date.now();
await page.getByRole("button", { name: "Revise with notes" }).click();
await page.getByRole("region", { name: "Human review" }).waitFor({ state: "hidden", timeout: 300 });
console.log(`review panel replaced optimistically in ${Date.now() - t1} ms`);
await page.locator(".detail .badge-completed").waitFor({ timeout: 20000 });
console.log("resumed and completed after review");
await page.screenshot({ path: `${out}/ui-after-review.png` });
await page.getByLabel("Usage this month").click();
await page.screenshot({ path: `${out}/ui-usage.png` });
console.log("console errors:", errors.length ? errors : "none");
await browser.close();
