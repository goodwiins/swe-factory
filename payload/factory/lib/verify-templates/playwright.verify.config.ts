// playwright.verify.config.ts (helper template; the agent never edits it)
import { defineConfig, devices } from '@playwright/test';
const PORT = Number(process.env.VERIFY_PORT);
const OUT = process.env.VERIFY_OUT as string;
const baseURL = `http://127.0.0.1:${PORT}`;
export default defineConfig({
  testDir: './e2e/verify',
  outputDir: `${OUT}/pw`,
  workers: 1, retries: 0, fullyParallel: false, timeout: 60_000,
  expect: { timeout: 10_000 },
  // The helper's reporter (lib/verify_pw_reporter.mjs) sends the results down
  // the helper's pipe, never to a file the test could write (GOO-874).
  reporter: [['list'], [process.env.VERIFY_REPORTER as string]],
  use: { ...devices['Desktop Chrome'], baseURL, colorScheme: 'light',
         deviceScaleFactor: 1, viewport: { width: 1280, height: 800 },
         trace: 'off', video: 'off' },
  webServer: {
    command: `env NEXT_TELEMETRY_DISABLED=1 NEXT_PUBLIC_VISUAL_TEST_FIXTURES=1 BACKEND_URL=http://127.0.0.1:9 NEXT_PUBLIC_API_BASE_URL=${baseURL}/api/v1 NEXT_PUBLIC_SUPABASE_URL=http://127.0.0.1:9 NEXT_PUBLIC_SUPABASE_ANON_KEY=visual-test-anon-key corepack pnpm@10.18.2 exec next dev --hostname 127.0.0.1 --port ${PORT}`,
    url: `${baseURL}/verify-ready.txt`,
    reuseExistingServer: false, timeout: 150_000, stdout: 'pipe', stderr: 'pipe',
  },
});
