const workflow = 'https://api.github.com/repos/watcharaponthod-code/vdstudio-actions/actions/workflows/vdstudio-shorts.yml/dispatches';

export default {
  async scheduled(_event, env) {
    if (!env.GITHUB_DISPATCH_TOKEN) throw new Error('Missing GITHUB_DISPATCH_TOKEN');
    const response = await fetch(workflow, {
      method: 'POST',
      headers: {
        'Authorization': 'Bearer ' + env.GITHUB_DISPATCH_TOKEN,
        'Accept': 'application/vnd.github+json',
        'Content-Type': 'application/json',
        'User-Agent': 'vdstudio-shorts-scheduler',
      },
      body: JSON.stringify({ ref: 'main', inputs: { mode: 'queue-publish', trigger: 'cloudflare' } }),
    });
    if (!response.ok) throw new Error('GitHub dispatch failed with HTTP ' + response.status);
    const run = response.status === 204 ? null : await response.json();
    console.log('VDstudio Shorts dispatch accepted', run?.workflow_run_id ?? '');
  },
};
