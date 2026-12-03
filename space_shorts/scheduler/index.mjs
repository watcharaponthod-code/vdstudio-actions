const vdstudio = {
  label: 'VDstudio Shorts',
  path: 'vdstudio-actions/actions/workflows/vdstudio-shorts.yml',
};
const velic = {
  label: 'Velic Studio Shorts',
  path: 'velic-studio-actions/actions/workflows/velic-shorts.yml',
};

async function dispatch(target, token) {
  if (!token) throw new Error(target.label + ' is missing its dispatch credential');
  const url = 'https://api.github.com/repos/watcharaponthod-code/' + target.path + '/dispatches';
  const response = await fetch(url, {
    method: 'POST',
    headers: {
      'Authorization': 'Bearer ' + token,
      'Accept': 'application/vnd.github+json',
      'Content-Type': 'application/json',
      'User-Agent': 'vdstudio-shorts-scheduler',
    },
    body: JSON.stringify({ ref: 'main', inputs: { mode: 'queue-publish', trigger: 'cloudflare' } }),
  });
  if (!response.ok) throw new Error(target.label + ' dispatch failed with HTTP ' + response.status);
  const run = response.status === 204 ? null : await response.json();
  console.log(target.label + ' dispatch accepted', run?.workflow_run_id ?? '');
}

export default {
  async scheduled(_event, env) {
    const jobs = [dispatch(vdstudio, env.GITHUB_DISPATCH_TOKEN)];
    if (env.VELIC_GITHUB_DISPATCH_TOKEN) jobs.push(dispatch(velic, env.VELIC_GITHUB_DISPATCH_TOKEN));
    const results = await Promise.allSettled(jobs);
    const errors = results.filter(result => result.status === 'rejected');
    if (errors.length) throw new Error(errors.map(error => error.reason.message).join('; '));
  },
};
