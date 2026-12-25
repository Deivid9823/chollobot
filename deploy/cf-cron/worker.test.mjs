import { test } from 'node:test';
import assert from 'node:assert/strict';
import worker, { dispatchWorkflow, hayOrdenes, tic } from './worker.js';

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
  assert.deepEqual(JSON.parse(captured.init.body), { ref: 'main', inputs: { dry_run: false, solo_ordenes: false } });
});

test('fetch responde 200 informativo sin disparar workflows', async () => {
  const res = await worker.fetch();
  assert.equal(res.status, 200);
  assert.match(await res.text(), /solo Cron Trigger/);
});

const ENV = { GH_PAT: 'pat', TELEGRAM_TOKEN: 'tok\n', TELEGRAM_CHAT_ID: '77, 88' };

function red(updates, status = 200) {
  const llamadas = [];
  const f = async (url, init) => {
    llamadas.push({ url, body: JSON.parse(init.body) });
    return url.includes('api.telegram.org')
      ? new Response(JSON.stringify({ ok: true, result: updates }), { status })
      : new Response(null, { status: 204 });
  };
  return { f, llamadas, disparos: () => llamadas.filter((c) => c.url.includes('api.github.com')) };
}

test('a las :00 y :30 lanza el barrido sin mirar Telegram', async () => {
  for (const minuto of [0, 30]) {
    const r = red([]);
    await tic(minuto, ENV, r.f);
    assert.equal(r.llamadas.length, 1);
    assert.equal(r.disparos()[0].body.inputs.solo_ordenes, false);
  }
});

test('un mensaje o un botón de David lanza solo las órdenes; sin confirmar la lectura', async () => {
  for (const u of [{ message: { chat: { id: 77 } } }, { callback_query: { message: { chat: { id: 88 } } } }]) {
    const r = red([u]);
    await tic(12, ENV, r.f);
    assert.equal(r.disparos()[0].body.inputs.solo_ordenes, true);
    assert.equal(r.llamadas[0].url, 'https://api.telegram.org/bottok/getUpdates');
    assert.equal('offset' in r.llamadas[0].body, false);
  }
});

test('mensajes de otros, silencio, error o sin configurar: no lanza nada', async () => {
  for (const [u, status] of [[[{ message: { chat: { id: 5 } } }], 200], [[], 200], [[{ message: { chat: { id: 77 } } }], 409]]) {
    const r = red(u, status);
    await tic(12, ENV, r.f);
    assert.equal(r.disparos().length, 0);
  }
  assert.equal(await hayOrdenes({ GH_PAT: 'pat' }, () => assert.fail('no debe llamar')), false);
});
