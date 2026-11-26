// e2e/verify/_verify.ts (helper template; the agent never edits it)
import { test as base, expect, type Page } from '@playwright/test';
import fs from 'node:fs';
import path from 'node:path';
const OUT = process.env.VERIFY_OUT as string;
const ORIGIN = `http://127.0.0.1:${process.env.VERIFY_PORT}`;
export const test = base.extend<{ verifyHealth: void }>({
  verifyHealth: [async ({ context, page }, use, info) => {
    const h = { test: info.titlePath.join(' > '), repeat: info.repeatEachIndex,
                documents: [] as { path: string; status: number }[], pageErrors: [] as string[],
                consoleErrors: [] as string[], unmocked: [] as string[], blocked: [] as string[],
                dialog: false, labels: [] as string[], issues: 0 };
    // Registered first, so every route the test adds later runs before it.
    await context.route('**/*', (route) => {
      const req = route.request();
      const u = new URL(req.url());
      if (u.protocol === 'data:' || u.protocol === 'blob:') return route.fallback();
      if (u.origin !== ORIGIN) { h.blocked.push(u.origin); return route.abort('blockedbyclient'); }
      if (u.pathname.startsWith('/api/')) { h.unmocked.push(`${req.method()} ${u.pathname}`); return route.abort('failed'); }
      return route.fallback();
    });
    page.on('response', (r) => {
      if (r.request().isNavigationRequest() && r.frame() === page.mainFrame())
        h.documents.push({ path: new URL(r.url()).pathname, status: r.status() });
    });
    page.on('pageerror', (e) => h.pageErrors.push(String(e.message).slice(0, 300)));
    page.on('console', (m) => { if (m.type() === 'error') h.consoleErrors.push(m.text().slice(0, 300)); });
    await use();
    // The overlay's label, read through its shadow root, visible or not (M20).
    const labels = await page.locator('#nextjs__container_errors_label').allTextContents()
      .catch(() => [] as string[]);
    h.labels = labels;
    h.dialog = labels.some((t) => /Build Error|Runtime Error/.test(t));
    h.issues = Number((await page.locator('[data-issues-count]').allTextContents()
      .catch(() => ['0']))[0] ?? 0) || 0;
    fs.appendFileSync(path.join(OUT, 'health.jsonl'), JSON.stringify(h) + '\n');
  }, { auto: true }],
});
export { expect };
export async function shot(page: Page, state: string): Promise<void> {
  if (!/^[a-z0-9][a-z0-9-]{0,60}$/.test(state)) throw new Error(`bad state name: ${state}`);
  fs.mkdirSync(path.join(OUT, 'shots'), { recursive: true });
  await page.screenshot({ path: path.join(OUT, 'shots', `${state}.png`), animations: 'disabled' });
}
