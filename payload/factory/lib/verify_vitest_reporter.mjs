// lib/verify_vitest_reporter.mjs: the vitest reporter of `F verify-run` and
// `F verify-confirm` (VERIFIER-SPEC 4.5 and 6.3; GOO-874).
//
// The report goes to FACTORY_VERIFY_REPORT_FD, the write end of a pipe the
// helper holds, with FACTORY_VERIFY_NONCE in it, as the pytest plugin's does
// since GOO-863. It never goes to a file: the run's out folder is one the
// test process may write. The Node preload (lib/verify_net_guard.cjs) takes
// both variables out of process.env before vitest's CLI or the repo's config
// runs and hands them to this module only, so neither that code nor the
// workers vitest starts later ever see them. On
// macOS Node gives a child process no descriptor beyond its stdio, so a forked
// worker has no handle on the pipe either. A test that reaches the pipe
// anyway (pool threads share the process's descriptors) can only add bytes to
// it, which voids the run: the helper needs exactly one JSON document with
// the nonce.
//
// The helper copies this file to <worktree>/frontend/verify-vitest-reporter.mjs
// before each vitest invocation and removes it after: vite refuses to load a
// module outside the project's allowed folders, and the helper's lib folder
// is outside them. vitest runs with `--reporter=./verify-vitest-reporter.mjs`.
//
// The report has the shape of vitest's JSON reporter, the part the helper
// reads: {testResults: [{name, status, message, assertionResults:
// [{ancestorTitles, fullName, title, status, failureMessages}]}]}, built as
// vitest 3's JsonReporter builds it, plus `reporter`, `version` and `nonce`.
// It is written once, when the run ends (onTestRunEnd, or onFinished on a
// vitest without it). A run that ends earlier (a crash, a kill) writes none,
// and the helper reads that as no result.
import fs from 'node:fs';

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

const STATUS = { fail: 'failed', only: 'pending', pass: 'passed', run: 'pending', skip: 'skipped',
                 todo: 'todo', queued: 'pending' };

function testsOf(task) {
  const out = [];
  for (const t of (task && task.tasks) || []) {
    if (t.type === 'test' || t.type === 'custom') out.push(t);
    else out.push(...testsOf(t));
  }
  return out;
}

function errorText(e) {
  if (e && typeof e === 'object') return String(e.stack || e.message || '');
  return String(e);
}

function fileResult(file) {
  const tests = testsOf(file);
  const assertionResults = tests.map((t) => {
    const ancestorTitles = [];
    for (let s = t.suite; s; s = s.suite) ancestorTitles.push(s.name);
    ancestorTitles.reverse();
    const state = (t.result && t.result.state) || t.mode;
    return {
      ancestorTitles,
      fullName: t.name ? [...ancestorTitles, t.name].join(' ') : ancestorTitles.join(' '),
      title: t.name,
      status: STATUS[state] || 'skipped',
      failureMessages: ((t.result && t.result.errors) || []).map(errorText),
    };
  });
  const errors = (file.result && file.result.errors) || [];
  const failed = (file.result && file.result.state === 'fail')
    || tests.some((t) => t.result && t.result.state === 'fail');
  return {
    name: file.filepath,
    status: failed ? 'failed' : 'passed',
    message: (errors[0] && errors[0].message) || '',
    assertionResults,
  };
}

export default class FactoryVerifyVitestReporter {
  onInit(ctx) {
    this.ctx = ctx;
  }

  onTestRunEnd(modules) {
    const files = (modules || []).map((m) => m && m.task).filter(Boolean);
    this.finish(files.length === (modules || []).length ? files : this.allFiles());
  }

  onFinished(files) {
    this.finish(files || this.allFiles());
  }

  allFiles() {
    return (this.ctx && this.ctx.state && this.ctx.state.getFiles()) || [];
  }

  // GOO-888: every pool vitest resolved for this run, the root config's and
  // each project's, with the pools poolMatchGlobs names. The helper runs
  // vitest with --pool=forks and voids a run that reports any other pool: in
  // threads or vmThreads the test shares this process, its pipe and this
  // reporter's memory. `null` when they cannot be read, which the helper
  // also voids.
  pools() {
    try {
      const configs = [this.ctx.config, ...((this.ctx.projects || []).map((p) => p && p.config))];
      const out = new Set();
      for (const c of configs) {
        if (!c) continue;
        out.add(String(c.pool));
        for (const g of c.poolMatchGlobs || []) out.add(String(g && g[1]));
      }
      return [...out].sort();
    } catch {
      return null;
    }
  }

  finish(files) {
    if (sent) return;
    send({ reporter: 'factory-verify-vitest', version: (this.ctx && this.ctx.version) || null,
           pools: this.pools(), testResults: files.map(fileResult) });
  }
}
