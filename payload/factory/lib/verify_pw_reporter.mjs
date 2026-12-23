// lib/verify_pw_reporter.mjs: the Playwright reporter of `F verify-run` and
// `F verify-confirm` (VERIFIER-SPEC 4.5 and 6.3; GOO-874).
//
// The template playwright.verify.config.ts names this file through
// VERIFY_REPORTER, so Playwright loads it in its own runner process. The
// report goes to FACTORY_VERIFY_REPORT_FD, the write end of a pipe the helper
// holds, with FACTORY_VERIFY_NONCE in it, as the pytest plugin's does since
// GOO-863. It never goes to a file: the run's out folder is one the test
// process may write. The Node preload (lib/verify_net_guard.cjs) takes both
// variables out of process.env before Playwright's CLI runs and hands them to
// this module only, so no worker or dev server ever sees them. On macOS Node
// gives a child process no descriptor beyond its stdio, so they have no
// handle on the pipe either. The helper needs exactly one JSON document with
// the nonce.
//
// The report has the shape of Playwright's JSON reporter, the part the helper
// reads: {config: {version}, suites, errors}. Each suite is {title, file,
// specs, suites}; each spec is {title, file, tests: [{repeatEachIndex,
// expectedStatus, status, results: [{status, retry, error}]}]}. Unlike the
// JSON reporter, the file suites of each repeat are not merged: every test
// entry names its repeatEachIndex. Files are relative to the config's rootDir.
// The report is written once, in onEnd. A run that ends earlier (a crash, a
// kill) writes none, and the helper reads that as no result.
import fs from 'node:fs';
import path from 'node:path';

const WRITE_WAIT_MS = 30000;

// The channel comes from the Node preload (lib/verify_net_guard.cjs), which
// took it out of the environment before the runner's or the repo's code
// ran; without the preload (the reporter's own tests), from the environment.
function channel() {
  const take = globalThis[Symbol.for('factory.verify.reportChannel')];
  if (typeof take === 'function') {
    const held = take();
    return held ? { fd: held.fd, nonce: held.nonce || '' } : { fd: null, nonce: '' };
  }
  const raw = process.env.FACTORY_VERIFY_REPORT_FD;
  const nonce = process.env.FACTORY_VERIFY_NONCE;
  delete process.env.FACTORY_VERIFY_REPORT_FD;
  delete process.env.FACTORY_VERIFY_NONCE;
  const fd = /^\d+$/.test(String(raw ?? '').trim()) ? Number(raw) : null;
  return { fd, nonce: nonce || '' };
}

const CHANNEL = channel();
let sent = false;

// The whole report on the pipe, then the pipe closed. A write that fails
// (the descriptor was closed or is not a pipe) leaves the helper a short or
// missing report, which it reads as no result.
function send(report) {
  if (sent) return;
  sent = true;
  if (CHANNEL.fd === null) return;
  const buf = Buffer.from(JSON.stringify({ ...report, nonce: CHANNEL.nonce }));
  const pause = new Int32Array(new SharedArrayBuffer(4));
  const end = Date.now() + WRITE_WAIT_MS;
  let off = 0;
  try {
    while (off < buf.length) {
      try {
        off += fs.writeSync(CHANNEL.fd, buf, off, buf.length - off);
      } catch (e) {
        if (!e || e.code !== 'EAGAIN' || Date.now() > end) throw e;
        Atomics.wait(pause, 0, 0, 10);
      }
    }
  } catch {
    // no report: the helper fails the invocation closed
  }
  try {
    fs.closeSync(CHANNEL.fd);
  } catch {
    // already closed
  }
}

function plainError(e) {
  if (!e || typeof e !== 'object') return { message: String(e) };
  const out = {};
  for (const k of ['message', 'stack', 'value', 'location', 'snippet']) {
    if (e[k] !== undefined) out[k] = e[k];
  }
  return out;
}

export default class FactoryVerifyPlaywrightReporter {
  constructor() {
    this.config = null;
    this.root = null;
    this.errors = [];
  }

  printsToStdio() {
    return false;
  }

  onBegin(config, suite) {
    this.config = config;
    this.root = suite;
  }

  onError(error) {
    this.errors.push(plainError(error));
  }

  onEnd(result) {
    const rootDir = (this.config && this.config.rootDir) || '';
    const rel = (f) => (f ? path.relative(rootDir, f).split(path.sep).join('/') : '');
    const suiteRow = (s) => {
      if (!s.allTests().length) return null;
      return {
        title: s.title,
        file: rel(s.location && s.location.file),
        specs: s.tests.map((t) => ({
          title: t.title,
          file: rel(t.location && t.location.file),
          tests: [{
            repeatEachIndex: t.repeatEachIndex,
            expectedStatus: t.expectedStatus,
            status: t.outcome(),
            results: t.results.map((r) => ({ status: r.status, retry: r.retry,
                                             ...(r.error ? { error: plainError(r.error) } : {}) })),
          }],
        })),
        suites: s.suites.map(suiteRow).filter(Boolean),
      };
    };
    const suites = [];
    for (const project of (this.root && this.root.suites) || []) {
      for (const file of project.suites || []) {
        const row = suiteRow(file);
        if (row) suites.push(row);
      }
    }
    send({ reporter: 'factory-verify-playwright',
           config: { version: (this.config && this.config.version) || null },
           status: (result && result.status) || null, suites, errors: this.errors });
  }
}
