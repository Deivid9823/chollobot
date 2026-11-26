import { test } from 'node:test';
import assert from 'node:assert/strict';
import worker, { dispatchWorkflow } from './worker.js';

test('dispatchWorkflow omite sin error si falta GH_PAT', async () => {
  let called = false;
  const res = await dispatchWorkflow({}, async () => {
    called = true;
    return new Response(null, { status: 204 });
  });
  assert.equal(called, false);
  assert.equal(res.skipped, true);
});

test('dispatchWorkflow envia POST correcto a GitHub Actions workflow_dispatch', async () => {
  let captured = null;
  const env = {
    GH_PAT: 'github_pat_test_123',
    GH_OWNER: 'Deivid9823',
    GH_REPO: 'chollobot',
    GH_WORKFLOW: 'chollobot.yml',
    GH_REF: 'main',
  };
  const res = await dispatchWorkflow(env, async (url, init) => {
    captured = { url, init };
    return new Response(null, { status: 204 });
  });
  assert.equal(res.ok, true);
  assert.equal(res.status, 204);
  assert.equal(
    captured.url,
    'https://api.github.com/repos/Deivid9823/chollobot/actions/workflows/chollobot.yml/dispatches',
  );
  assert.equal(captured.init.method, 'POST');
  assert.equal(captured.init.headers.Authorization, 'Bearer github_pat_test_123');
  assert.deepEqual(JSON.parse(captured.init.body), { ref: 'main', inputs: { dry_run: false } });
});

test('fetch responde 200 informativo sin disparar workflows', async () => {
  const res = await worker.fetch();
  assert.equal(res.status, 200);
  assert.match(await res.text(), /solo Cron Trigger/);
});
