// Disparador de CholloBot, cada minuto: a las :00 y :30 lanza el barrido de ofertas en GitHub Actions; el resto del
// tiempo escucha Telegram y, si David ha escrito o pulsado un botón, lanza el workflow solo para contestarle.
export async function dispatchWorkflow(env, fetchImpl = fetch, soloOrdenes = false) {
  if (!env.GH_PAT) {
    console.log('GH_PAT no configurado todavía; ejecuta: npx wrangler secret put GH_PAT');
    return { ok: false, skipped: true, reason: 'missing_pat' };
  }
  const owner = env.GH_OWNER || 'Deivid9823';
  const repo = env.GH_REPO || 'chollobot';
  const workflow = env.GH_WORKFLOW || 'chollobot.yml';
  const ref = env.GH_REF || 'main';
  const url = `https://api.github.com/repos/${owner}/${repo}/actions/workflows/${workflow}/dispatches`;

  const res = await fetchImpl(url, {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${env.GH_PAT}`,
      Accept: 'application/vnd.github+json',
      'X-GitHub-Api-Version': '2022-11-28',
      'User-Agent': 'chollobot-cron-worker',
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ ref, inputs: { dry_run: false, solo_ordenes: soloOrdenes } }),
  });

  if (!res.ok) {
    const body = await res.text().catch(() => '');
    throw new Error(`GitHub dispatch falló (${res.status}): ${body.slice(0, 300)}`);
  }
  console.log(`workflow_dispatch OK (${res.status}) -> ${owner}/${repo}/${workflow}@${ref}`);
  return { ok: true, status: res.status };
}

// Espera hasta 45 s a que haya algo nuevo. Sin offset, Telegram no lo da por leído: lo lee y lo contesta mando.py.
export async function hayOrdenes(env, fetchImpl = fetch) {
  if (!env.TELEGRAM_TOKEN || !env.TELEGRAM_CHAT_ID) return false;
  const res = await fetchImpl(`https://api.telegram.org/bot${env.TELEGRAM_TOKEN.trim()}/getUpdates`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ timeout: 45, allowed_updates: ['message', 'callback_query'] }),
  });
  if (!res.ok) return false; // 409: mando.py está leyendo en este momento
  const mios = env.TELEGRAM_CHAT_ID.split(',').map((x) => x.trim());
  const { result = [] } = await res.json();
  return result.some((u) => mios.includes(String((u.message ?? u.callback_query?.message)?.chat?.id)));
}

export async function tic(minuto, env, fetchImpl = fetch) {
  if (minuto % 30 === 0) return dispatchWorkflow(env, fetchImpl);
  if (minuto % 30 === 1) return null; // el barrido recién lanzado ya atiende las órdenes
  return (await hayOrdenes(env, fetchImpl)) ? dispatchWorkflow(env, fetchImpl, true) : null;
}

export default {
  async scheduled(controller, env, ctx) {
    ctx.waitUntil(tic(new Date(controller.scheduledTime).getUTCMinutes(), env));
  },

  async fetch() {
    // No exponemos disparo público por HTTP para evitar abusos de minutos de Actions.
    return new Response('chollobot-cron activo (solo Cron Trigger)\n', {
      status: 200,
      headers: { 'content-type': 'text/plain; charset=utf-8' },
    });
  },
};
