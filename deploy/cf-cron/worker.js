// Cloudflare Worker con Cron Trigger (*/10 * * * *) para disparar workflow_dispatch en CholloBot.
export async function dispatchWorkflow(env, fetchImpl = fetch) {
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
    body: JSON.stringify({ ref, inputs: { dry_run: false } }),
  });

  if (!res.ok) {
    const body = await res.text().catch(() => '');
    throw new Error(`GitHub dispatch falló (${res.status}): ${body.slice(0, 300)}`);
  }
  console.log(`workflow_dispatch OK (${res.status}) -> ${owner}/${repo}/${workflow}@${ref}`);
  return { ok: true, status: res.status };
}

export default {
  async scheduled(_controller, env, ctx) {
    ctx.waitUntil(dispatchWorkflow(env));
  },

  async fetch() {
    // No exponemos disparo público por HTTP para evitar abusos de minutos de Actions.
    return new Response('chollobot-cron activo (solo Cron Trigger)\n', {
      status: 200,
      headers: { 'content-type': 'text/plain; charset=utf-8' },
    });
  },
};
