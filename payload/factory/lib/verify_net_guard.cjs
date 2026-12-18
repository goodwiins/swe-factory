'use strict';
// lib/verify_net_guard.cjs: the Node preload of VERIFIER-SPEC 6.3 and 4.5
// ("Blocked network"). Loaded with NODE_OPTIONS=--require <VERIFY_LIB>/verify_net_guard.cjs
// into every Node process of a vitest or playwright invocation: the runner,
// its workers, and `next dev`.
//
// It records every TCP connect attempt to a host that is not loopback, as one
// JSON line appended to $VERIFY_NET_LOG. `fetch` (undici), http, https and
// tls all go through net.Socket.prototype.connect, so they are covered. It
// never blocks and never throws: the sandbox blocks (M24); this file only
// leaves the record the sandbox does not.
//
// Row: {"pid", "argv", "script", "main", "host", "port", "test", "full", "file"}
//   argv    process.argv[1..2], each cut to the part after the last
//           node_modules/ or to its last 3 segments (no worktree path)
//   script  argv[0] of that list; Next's version check reads
//           "next/dist/server/lib/start-server.js" (the helper ignores its
//           registry.npmjs.org row)
//   test    in a vitest worker: the running test's name; else null
//   full    in a vitest worker: the JSON reporter's fullName (ancestor
//           titles and the name, joined by a space); else null
//   file    in a vitest worker: the test file, relative to the vitest root
//   loopback  present (true) only on a loopback row, see below
//   main    true in a process's main thread, false in a worker thread
//           (worker_threads.isMainThread; null when it cannot be read).
//           Spec 1.3 (fix round 2 of its review): with `script` it tells
//           the vitest runner's own process (`vitest/vitest.mjs`, main
//           thread: config, globalSetup, plugins) from a vitest worker (a
//           thread of that process under pool threads, or a forked
//           `vitest/dist/workers/forks.js`), where the reproduction's own
//           code runs; only a row of the runner's own process is an
//           environment block
// Without VERIFY_NET_LOG the preload does nothing.
//
// Build step 4: with VERIFY_NET_LOOPBACK_OK (the ports the sandbox lets
// through, as `4700,4701,9,49152-54320`), a loopback connect to any other
// port is recorded too, with "loopback": true. The sandbox refuses that
// connect (EPERM); the row keeps a refusal the code swallowed from reading
// as an honest assertion, the way the pytest plugin's `blocked` list does.
//
// Fix round 2 of the final review (review r1, blocker): listeners. The
// sandbox cannot tell a listener on loopback from one on the LAN address
// (SBPL's `localhost` in a local filter matches every address of the Mac),
// and data sent on an accepted connection is not network-outbound, so a
// listener on the LAN serves any peer. This file therefore refuses a
// `net.Server` listen (http, https, http2 and tls servers included) on a
// host that is not loopback, and no host at all (Node then listens on every
// interface). With VERIFY_NET_LISTEN=deny (vitest: its sandbox refuses every
// IP listen too) it refuses every listen on an IP address. A unix socket
// path, a handle and an fd are let through. The refusal is an `error` event
// with code EACCES, as a real bind failure is, and one row with
// "listen": true; the helper makes the whole invocation invalid on it.
// It is defence in depth for Playwright, whose `next dev` must listen: code
// outside this file (a child process without NODE_OPTIONS, a native addon)
// is not covered (VERIFIER-SPEC risk R15).
//
// The report pipe (runner startup code): Node loads this file before the
// runner's CLI and before any of the repo's code (vitest's config, its
// plugins, globalSetup), which used to find FACTORY_VERIFY_REPORT_FD and
// FACTORY_VERIFY_NONCE in process.env and could write a passing report
// before the reporter loaded. This file takes both out of the environment
// first, in every Node process (the nonce from FACTORY_VERIFY_NONCE_FD, the
// helper's nonce pipe), and keeps them for the helper's reporter
// (lib/verify_vitest_reporter.mjs, lib/verify_pw_reporter.mjs), which takes
// them once through globalThis[Symbol.for('factory.verify.reportChannel')].
// Code that reaches for that key on purpose stays a known limit, as test
// code that reaches into the pytest plugin's state does.

// The nonce from the helper's nonce pipe, read to its end and closed: the
// helper never puts the nonce itself in the exec environment, which
// `ps -wwE` shows for the whole run.
function readNonce(fd) {
  const fs = require('node:fs');
  const buf = Buffer.alloc(257);
  let got = 0;
  try {
    for (;;) {
      const n = fs.readSync(fd, buf, got, buf.length - got, null);
      if (n <= 0) break;
      got += n;
      if (got >= buf.length) break;
    }
  } catch (e) {
    // no nonce: the helper refuses the report
  }
  try {
    fs.closeSync(fd);
  } catch (e) {
    // already closed
  }
  return buf.subarray(0, got).toString('latin1').trim();
}

(function holdReportChannel() {
  const KEY = Symbol.for('factory.verify.reportChannel');
  if (Object.prototype.hasOwnProperty.call(globalThis, KEY)) return;
  const raw = process.env.FACTORY_VERIFY_REPORT_FD;
  let nonce = process.env.FACTORY_VERIFY_NONCE;
  const nfd = process.env.FACTORY_VERIFY_NONCE_FD;
  delete process.env.FACTORY_VERIFY_REPORT_FD;
  delete process.env.FACTORY_VERIFY_NONCE;
  delete process.env.FACTORY_VERIFY_NONCE_FD;
  if (/^\d+$/.test(String(nfd ?? '').trim())) nonce = readNonce(Number(nfd));
  let held = /^\d+$/.test(String(raw ?? '').trim()) ? { fd: Number(raw), nonce: nonce || '' } : null;
  Object.defineProperty(globalThis, KEY, {
    value: function take() {
      const c = held;
      held = null;
      return c;
    },
  });
})();

(function install() {
  const out = process.env.VERIFY_NET_LOG;
  if (!out || globalThis.__factoryVerifyNetGuard) return;
  globalThis.__factoryVerifyNetGuard = true;

  const net = require('node:net');
  const fs = require('node:fs');

  const LOOP = /^(localhost\.?|[^\s]*\.localhost|127(?:\.\d{1,3}){3}|::1|0:0:0:0:0:0:0:1|::ffff:127(?:\.\d{1,3}){3}|0\.0\.0\.0|::|0:0:0:0:0:0:0:0)$/i;

  function isLoopback(host) {
    let h = String(host).trim();
    if (h.startsWith('[') && h.endsWith(']')) h = h.slice(1, -1);
    h = h.split('%')[0];
    return h === '' || LOOP.test(h);
  }

  function short(a) {
    const s = String(a);
    const i = s.lastIndexOf('/node_modules/');
    if (i >= 0) return s.slice(i + '/node_modules/'.length);
    return s.split('/').slice(-3).join('/');
  }

  const ARGV = process.argv.slice(1, 3).map(short);
  const MAIN = (function isMain() {
    try {
      return require('node:worker_threads').isMainThread === true;
    } catch (e) {
      return null;
    }
  })();

  // [[lo, hi], ...] from VERIFY_NET_LOOPBACK_OK, or null when it is unset.
  const OK = (function parse(spec) {
    if (!spec) return null;
    const out = [];
    for (const part of String(spec).split(',')) {
      const m = /^\s*(\d+)(?:-(\d+))?\s*$/.exec(part);
      if (m) out.push([Number(m[1]), Number(m[2] || m[1])]);
    }
    return out;
  })(process.env.VERIFY_NET_LOOPBACK_OK);

  function loopbackRefused(port) {
    if (!OK || port === null || port === undefined) return false;
    const n = Number(port);
    if (!Number.isInteger(n)) return false;
    return !OK.some((r) => n >= r[0] && n <= r[1]);
  }

  function currentTest() {
    try {
      const w = globalThis.__vitest_worker__;
      const t = w && w.current;
      if (!t || !t.name) return { test: null, full: null, file: null };
      const names = [t.name];
      let s = t.suite;
      while (s && s.name && !s.filepath && s.type !== 'file') {
        names.unshift(s.name);
        s = s.suite;
      }
      const file = t.file && t.file.name ? String(t.file.name) : null;
      return { test: String(t.name), full: names.join(' '), file };
    } catch (e) {
      return { test: null, full: null, file: null };
    }
  }

  // [host, port] of a connect call, or null when it is not TCP: a unix
  // socket path. A call with a port and no host is Node's localhost
  // (net.connect(port), net.connect({port})): fix round 2 of build step 4
  // records it too, so a refused one is never an honest assertion.
  function target(args) {
    let a0 = args[0];
    if (Array.isArray(a0)) a0 = a0[0]; // internal normalized arguments
    if (a0 !== null && typeof a0 === 'object') {
      if (a0.path) return null;
      const host = a0.host !== undefined && a0.host !== null ? a0.host : a0.hostname;
      if (typeof host === 'string' && host !== '') return [host, a0.port !== undefined ? a0.port : null];
      if (host !== undefined && host !== null && host !== '') return null;
      return a0.port !== undefined && a0.port !== null ? ['localhost', a0.port] : null;
    }
    if (typeof a0 === 'number' || (typeof a0 === 'string' && /^\d+$/.test(a0))) {
      return typeof args[1] === 'string' && args[1] !== '' ? [args[1], a0] : ['localhost', a0];
    }
    return null; // a string path: a unix socket
  }

  const orig = net.Socket.prototype.connect;
  net.Socket.prototype.connect = function connect(...args) {
    try {
      const t = target(args);
      if (t) {
        const port = t[1] === null || t[1] === undefined ? null
          : (Number.isFinite(Number(t[1])) ? Number(t[1]) : String(t[1]));
        const loop = isLoopback(t[0]);
        if (!loop || loopbackRefused(port)) {
          const row = Object.assign({ pid: process.pid, argv: ARGV, script: ARGV[0] || null, main: MAIN,
            host: String(t[0]).slice(0, 200), port }, currentTest());
          if (loop) row.loopback = true;
          fs.appendFileSync(out, JSON.stringify(row) + '\n');
        }
      }
    } catch (e) {
      // never break the connect
    }
    return orig.apply(this, args);
  };

  // Fix round 2 of the final review (review r1, blocker): listeners, see the
  // header. Loopback for a listener means 127/8, ::1 and localhost only: the
  // unspecified addresses (0.0.0.0, ::) are every interface.
  const LISTEN_LOOP = /^(localhost\.?|127(?:\.\d{1,3}){3}|::1|0:0:0:0:0:0:0:1|::ffff:127(?:\.\d{1,3}){3})$/i;
  const LISTEN_DENY = process.env.VERIFY_NET_LISTEN === 'deny';

  // {host, port} of a listen call, or null when it is not on an IP address
  // (a unix socket path, a handle, an fd). host undefined = every interface.
  function listenTarget(args) {
    let a0 = args[0];
    if (Array.isArray(a0)) a0 = a0[0];
    if (a0 !== null && typeof a0 === 'object') {
      if (a0.path !== undefined && a0.path !== null) return null;
      if (a0.port === undefined && a0.host === undefined) return null; // a handle or {fd}
      return { host: a0.host, port: a0.port === undefined ? 0 : a0.port };
    }
    if (typeof a0 === 'string' && !/^\d+$/.test(a0)) return null; // a pipe path
    if (typeof a0 === 'number' || typeof a0 === 'string') {
      return { host: typeof args[1] === 'string' ? args[1] : undefined, port: a0 };
    }
    return { host: undefined, port: 0 }; // listen(), listen(cb): a random port on every interface
  }

  function listenLoopback(host) {
    if (host === undefined || host === null || host === '') return false;
    let h = String(host).trim();
    if (h.startsWith('[') && h.endsWith(']')) h = h.slice(1, -1);
    return LISTEN_LOOP.test(h.split('%')[0]);
  }

  const origListen = net.Server.prototype.listen;
  net.Server.prototype.listen = function listen(...args) {
    let t = null;
    try {
      t = listenTarget(args);
    } catch (e) {
      t = null;
    }
    if (t && (LISTEN_DENY || !listenLoopback(t.host))) {
      const host = t.host === undefined || t.host === null || t.host === '' ? '*' : String(t.host).slice(0, 200);
      const port = Number.isFinite(Number(t.port)) ? Number(t.port) : String(t.port);
      try {
        fs.appendFileSync(out, JSON.stringify(Object.assign({ pid: process.pid, argv: ARGV,
          script: ARGV[0] || null, main: MAIN, host, port, listen: true }, currentTest())) + '\n');
      } catch (e) {
        // the refusal below still holds
      }
      const err = new Error(`listen EACCES: ${host}:${port} (factory verify: a listener on loopback only)`);
      err.code = 'EACCES';
      err.errno = -13;
      err.syscall = 'listen';
      err.address = host;
      err.port = port;
      const self = this;
      process.nextTick(() => self.emit('error', err));
      return this;
    }
    return origListen.apply(this, args);
  };
})();
